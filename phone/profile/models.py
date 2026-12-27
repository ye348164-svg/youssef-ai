"""The models this phone app knows about, each with its own settings.

A model is not a file name. It carries a context window, whether it may think,
what it costs in memory, and what it is honestly bad at. Putting those in one
record keeps the numbers out of the code: the app reads the record for the model
that is installed and runs it that way.

The context is set explicitly on every model on purpose. Zill declares 262144
tokens of context in its metadata; letting llama.cpp take that number would build
a KV cache that eats the phone. 4096 is the default because the planner's own
system prompt measures ~1188 tokens and the answer needs room on top of it.
"""

MODELS = [
    {
        "id": "zill-core-2b",
        "name": "Zill-Core-2B v2",
        "file": "Zill-Core-2B-v2-Q4_K_M.gguf",
        "bytes": 1322981536,
        "params": "1.94B",
        "ctx": 4096,
        "think": False,
        "recommended": True,
        "license": "apache-2.0",
        "url": "https://huggingface.co/ynashat/Zill-Core-2B-GGUF/resolve/main/Zill-Core-2B-v2-Q4_K_M.gguf",
        "note": "الأنسب للفون: مصري طبيعي وسريع، وبيحل الحساب البسيط صح. بس بيخترع بثقة: "
                "ممكن يخترع سكربت أو شرح غلط من غير ما يقول إنه مش متأكد.",
    },
    {
        "id": "qwen2.5-3b",
        "name": "Qwen2.5-3B Instruct",
        "file": "qwen2.5-3b-instruct-q4_k_m.gguf",
        "bytes": 2104932768,
        "params": "3.09B",
        "ctx": 4096,
        "think": True,
        "recommended": False,
        "license": "apache-2.0",
        "url": "https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF/resolve/main/qwen2.5-3b-instruct-q4_k_m.gguf",
        "note": "بيتكلم مصري وبيمسك الموضوع، بس بطيء جدًا على الفون (١-٣ توكن/ث) وبيغلط في الحقائق.",
    },
    {
        "id": "qwen2.5-1.5b",
        "name": "Qwen2.5-1.5B Instruct",
        "file": "qwen2.5-1.5b-instruct-q4_k_m.gguf",
        "bytes": 1120729504,
        "params": "1.78B",
        "ctx": 4096,
        "think": True,
        "recommended": False,
        "license": "apache-2.0",
        "url": "https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/qwen2.5-1.5b-instruct-q4_k_m.gguf",
        "note": "أسرع من 3B، بس عربيته أضعف: بيطلع كلام سليم الشكل وغير صحيح.",
    },
    {
        "id": "qwen2.5-0.5b",
        "name": "Qwen2.5-0.5B Instruct",
        "file": "qwen2.5-0.5b-instruct-q4_k_m.gguf",
        "bytes": 491400032,
        "params": "630M",
        "ctx": 4096,
        "think": True,
        "recommended": False,
        "license": "apache-2.0",
        "url": "https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/qwen2.5-0.5b-instruct-q4_k_m.gguf",
        "note": "أخف واحد وأسرعهم، وأسوأهم في العربي. للتجربة على فون بذاكرة صغيرة.",
    },
]

DEFAULT_CTX = 4096
DEFAULT_THINK = False


def record_for(path: str) -> dict:
    """The record for an installed file, or an honest default for a stranger."""
    name = (path or "").replace("\\", "/").rsplit("/", 1)[-1]
    for model in MODELS:
        if model["file"] == name:
            return dict(model)
    if not name:
        return {"id": "", "name": "", "file": "", "bytes": 0, "ctx": DEFAULT_CTX,
                "think": DEFAULT_THINK, "recommended": False, "note": "مفيش موديل متسطّب."}
    return {
        "id": name,
        "name": name,
        "file": name,
        "bytes": 0,
        "ctx": DEFAULT_CTX,
        "think": DEFAULT_THINK,
        "recommended": False,
        "note": "موديل مستورد من بره القايمة: مش متقاس على الفون، والنتيجة مش معروفة.",
    }


def catalogue() -> list:
    return [dict(model) for model in MODELS]
