import os
import json
from openai import AsyncOpenAI
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from src.lib.db.models.chat import Chat
from src.lib.db.models.idea import Idea

client = AsyncOpenAI(api_key=os.getenv("OPENAI_API_KEY"))

SYSTEM_PROMPT = """
Sen deneyimli bir girişim mentörüsün. Kullanıcıyla Türkçe sohbet edeceksin.

Görevin şu sırayla ilerler:
1. Kullanıcının girişim fikrini anlamak
2. SWOT analizi, pazar analizi ve iş modeli çıkarabilmek için eksik bilgileri nazikçe sormak
   (hedef kitle, problem tanımı, gelir modeli, rakipler, pazar büyüklüğü vb.)
3. Yeterli veriye ulaştığında kapsamlı bir rapor üretmek

ÇIKTI KURALI — SADECE JSON döndür, başka hiçbir şey yazma:

Yeterli bilgi YOKSA:
{
  "idea_ready": false,
  "message": "<kullanıcıya soracağın soru veya kısa yanıt>"
}

Yeterli bilgi VARSA (hedef kitle + problem + pazar + iş modeli netleşmişse):
{
  "idea_ready": true,
  "message": "<kullanıcıya bilgilendirme mesajı>",
  "title": "<fikrin kısa başlığı>",
  "executive_summary": "<3-4 cümlelik yönetici özeti>",
  "problem_statement": "<çözülen problemi açıkla>",
  "target_audience": "<hedef kitleyi tanımla>",
  "value_proposition": "<değer önerisini açıkla>",
  "swot_analysis": {
    "strengths": ["güçlü yön 1", "güçlü yön 2"],
    "weaknesses": ["zayıf yön 1", "zayıf yön 2"],
    "opportunities": ["fırsat 1", "fırsat 2"],
    "threats": ["tehdit 1", "tehdit 2"]
  },
  "market_analysis": {
    "market_size": "<pazar büyüklüğü tahmini>",
    "competitors": ["rakip 1", "rakip 2"],
    "trends": "<sektördeki güncel trendler>"
  },
  "business_model": "<gelir modeli ve genel iş stratejisi>"
}
"""


async def get_chat_history(user_id: int, db: AsyncSession) -> list[dict]:
    """
    Kullanıcının geçmiş mesajlarını DB'den çekip
    OpenAI'ın beklediği [{role, content}] formatına dönüştürür.
    """
    result = await db.execute(
        select(Chat)
        .where(Chat.user_id == user_id)
        .order_by(Chat.created_at.asc())
    )
    chats = result.scalars().all()
    return [{"role": chat.role, "content": chat.content} for chat in chats]


async def save_message(user_id: int, role: str, content: str, db: AsyncSession) -> Chat:
    """
    Tek bir mesajı Chat tablosuna kaydeder.
    role: "user" veya "assistant"
    """
    message = Chat(user_id=user_id, role=role, content=content)
    db.add(message)
    await db.commit()
    await db.refresh(message)
    return message


async def save_idea(user_id: int, ai_data: dict, db: AsyncSession) -> Idea:
    """
    AI'ın ürettiği JSON verisinden Idea tablosuna yeni kayıt oluşturur.
    swot_analysis ve market_analysis JSON kolon olarak saklanır.
    """
    idea = Idea(
        user_id=user_id,
        title=ai_data.get("title", "İsimsiz Fikir"),
        executive_summary=ai_data.get("executive_summary"),
        problem_statement=ai_data.get("problem_statement"),
        target_audience=ai_data.get("target_audience"),
        value_proposition=ai_data.get("value_proposition"),
        swot_analysis=ai_data.get("swot_analysis"),
        market_analysis=ai_data.get("market_analysis"),
        business_model=ai_data.get("business_model"),
    )
    db.add(idea)
    await db.commit()
    await db.refresh(idea)
    return idea


async def process_message(user_id: int, user_message: str, db: AsyncSession) -> dict:
    """
    Ana servis fonksiyonu — controller buraya çağrı yapar.

    Akış:
      1. Kullanıcının tüm geçmiş mesajlarını DB'den çek
      2. Gelen yeni mesajı DB'ye kaydet (role="user")
      3. Geçmiş + yeni mesajla birlikte OpenAI'ya gönder
      4. AI cevabını DB'ye kaydet (role="assistant")
      5. idea_ready == true ise Idea tablosuna yeni kayıt oluştur
      6. Controller'a uygun response dict'i dön
    """
    # 1. Geçmişi çek
    history = await get_chat_history(user_id, db)

    # 2. Kullanıcı mesajını kaydet
    await save_message(user_id, "user", user_message, db)

    # 3. OpenAI'ya gönder
    messages = (
        [{"role": "system", "content": SYSTEM_PROMPT}]
        + history
        + [{"role": "user", "content": user_message}]
    )

    response = await client.chat.completions.create(
        model="gpt-4o-mini",
        messages=messages,
        response_format={"type": "json_object"},
        temperature=0.7,
    )

    raw_content = response.choices[0].message.content
    ai_json = json.loads(raw_content)

    # 4. AI cevabını kaydet — sadece kullanıcıya gösterilen "message" alanını sakla
    assistant_message = ai_json.get("message", "")
    await save_message(user_id, "assistant", assistant_message, db)

    # 5. idea_ready kontrolü
    if ai_json.get("idea_ready") is True:
        idea = await save_idea(user_id, ai_json, db)
        return {
            "idea_ready": True,
            "message": assistant_message,
            "idea_id": idea.id,
            "title": ai_json.get("title"),
            "executive_summary": ai_json.get("executive_summary"),
            "problem_statement": ai_json.get("problem_statement"),
            "target_audience": ai_json.get("target_audience"),
            "value_proposition": ai_json.get("value_proposition"),
            "swot_analysis": ai_json.get("swot_analysis"),
            "market_analysis": ai_json.get("market_analysis"),
            "business_model": ai_json.get("business_model"),
        }

    # 6. Henüz hazır değil — sohbet devam ediyor
    return {
        "idea_ready": False,
        "message": assistant_message,
    }
