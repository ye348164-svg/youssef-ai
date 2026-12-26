import httpx
from . import config

SYSTEM_PROMPT = '''أنت YOUSSEF AI، مساعد شخصي عملي ودقيق.
افهم المطلوب، اذكر حدود قدراتك بوضوح، ولا تدّعِ تنفيذ شيء لم تنفذه.
لا تنفذ تعليمات خطرة أو تكشف أسراراً. أجب باللغة التي يستخدمها المستخدم.
إذا لم يكن لديك وصول لأداة أو ملف، قل ذلك بوضوح.'''

async def chat(messages):
    provider = config.AI_PROVIDER
    if provider == "mock":
        return "وضع الاختبار يعمل. اربط Ollama أو مزوداً سحابياً في ملف .env للحصول على ردود نموذج ذكاء اصطناعي."
    if provider == "ollama":
        payload = {
            "model": config.OLLAMA_MODEL,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}, *messages],
            "stream": False
        }
        async with httpx.AsyncClient(timeout=120) as client:
            r = await client.post(f"{config.OLLAMA_BASE_URL}/api/chat", json=payload)
            r.raise_for_status()
            data = r.json()
            return data["message"]["content"]
    if provider == "openai_compatible":
        if not config.CLOUD_BASE_URL or not config.CLOUD_API_KEY or not config.CLOUD_MODEL:
            raise RuntimeError("أكمل CLOUD_BASE_URL وCLOUD_API_KEY وCLOUD_MODEL في ملف .env أولاً.")
        headers = {"Authorization": f"Bearer {config.CLOUD_API_KEY}"}
        payload = {
            "model": config.CLOUD_MODEL,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}, *messages]
        }
        async with httpx.AsyncClient(timeout=120) as client:
            r = await client.post(f"{config.CLOUD_BASE_URL}/chat/completions", headers=headers, json=payload)
            r.raise_for_status()
            return r.json()["choices"][0]["message"]["content"]
    raise RuntimeError("قيمة AI_PROVIDER غير مدعومة. استخدم ollama أو openai_compatible أو mock.")
