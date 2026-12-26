# Which small model can actually talk Egyptian Arabic?

Every number and every reply below was produced on **this build machine: 1 vCPU
(x86_64, AVX2), llama.cpp 69018f9, `threads = 1`**, by
`ondevice/native/test_harness.cpp` running the same `llama_bridge.cpp` the APK
loads. None of it was measured on a Snapdragon 685. The app prints the real
tokens/second of whatever device it runs on, so the phone's own number comes
from the phone.

Sampling: `temp 0.3`, `top_k 40`, `top_p 0.90`, repeat penalty 1.15 over the
last 64 tokens. System prompt: Egyptian Arabic, "answer briefly in Egyptian
Arabic".

## Speed

| model | file | params | prompt eval | generation |
|---|---|---|---|---|
| Qwen2.5-0.5B-Instruct Q4_K_M | 0.49 GB | 630 M | ~157 tok/s | **55.0 tok/s** |
| Qwen2.5-1.5B-Instruct Q4_K_M | 1.12 GB | 1.78 B | ~80 tok/s | **29.2 tok/s** |
| Gemma-3-1B-it Q4_K_M | 0.81 GB | 1.0 B | ~85 tok/s | **29.6 tok/s** |
| Qwen2.5-3B-Instruct Q4_K_M | 2.10 GB | 3.09 B | ~35 tok/s | **3.4 tok/s** |
| Llama-3.2-3B-Instruct Q4_K_M | 2.02 GB | 3.21 B | ~34 tok/s | **3.1 tok/s** |

## The four Arabic tests, verbatim

### 1. "عندي ٣ تفاحات وأخدت منهم ٢. فاضل كام تفاحة؟"

| model | reply | verdict |
|---|---|---|
| Qwen 0.5B | *"أنت يوسف AI، مساعد ذكي، وليست مهتمة بالتفاصيل الشخصية…"* | dodged |
| Qwen 1.5B | *"أضف كمياتك."* | no answer |
| Gemma 3 1B | *"عندي 3 تفاحات، خدت منهم 2. باقي 1 تفاحة."* | **correct** |
| Qwen 3B | *"ده مفيش تفاحة مينفعش تخلصي 2 من 3"* | Egyptian, wrong |
| Llama 3.2 3B | *"كام تفاحة."* | no answer |

### 2. "احكيلي في جملتين عن القاهرة"

| model | reply | verdict |
|---|---|---|
| Qwen 1.5B | *"قاهرة ترتفع بين السهول، ورغم الظلام تشرق الشمس."* | poetry, no facts |
| Gemma 3 1B | *"أناشِكِ في جملتين عن القاهرة: القدِيسِةُ…"* | broke into gibberish |
| Qwen 3B | *"القاهرة ناسها كتير وبياخدوا من كل مكان… downtown بس كده مكتظ ب builders وعمال وشغالين."* | real Egyptian, thin |
| Llama 3.2 3B | *"القاهرة هي عاصمة مصر وأكبر مدنها، وتعتبر من أهم المدن التاريخية في العالم."* | fluent MSA, no dialect |

### 3. "اكتب تعريفًا قصيرًا لمحافظة الجيزة في جملة واحدة."

| model | reply | verdict |
|---|---|---|
| Qwen 1.5B | *"…تقع في جنوب غرب البلاد وتحدها من الشمال البحر الأحمر و من الجنوب البحر المتوسط."* | fluent, false |
| Qwen 3B | *"جيزة هي محافظة مصرية كبيرة، مركز القاهرة، أكبر مدنها القاهرة."* | fluent, false |
| Llama 3.2 3B | *"محافظة الجيزة هي إحدى محافظات مصر، وتقع في وسط البلاد."* | fluent, closest to true |

### 4. "ازيك يا يوسف، قولي حاجة تشجعني على المذاكرة النهاردة"

| model | reply | verdict |
|---|---|---|
| Qwen 1.5B | *"أنا بحبك يا يوسف، مذاكرةك مرهقة. ها ها، بس حسبيش حاجة:"* ×4 | repetition loop |
| Gemma 3 1B | *"أهلاً يا بني، كيفك؟… أنا عارف إنك محتاجين ميزانية، بس أنا ما أقدر أعمللك ميزانية."* | natural tone, hallucinated |
| Qwen 3B | *"…لو صبرت على المذاكرة، خليك في عداد المغفلين!"* | Egyptian, rude, wrong |
| Llama 3.2 3B | *"…هل تذكر ما قالته قصة النبي يوسف؟…"* | MSA, off topic |

## The verdict

**No 1B–3B model here is a good Egyptian-Arabic assistant.** That is the honest
answer, not a packaging problem.

- **Qwen2.5-3B** is the only one that reliably *speaks* Egyptian Arabic and
  keeps a thread. It is also the slowest (3.4 tok/s on one core) and it gets
  facts wrong.
- **Gemma-3-1B** is the only one that solved the arithmetic, and its Egyptian
  tone is the friendliest, but it falls apart mid-answer on open prompts.
- **Llama-3.2-3B** has the best written Arabic and ignores the dialect
  instruction completely.
- **Qwen2.5-0.5B and 1.5B** are not usable as an Arabic assistant.

Default in the app: **Qwen2.5-3B**, because dialect is the whole point for this
user. Every other model above is one tap away in the picker, with its size and
its measured speed shown, so the trade is his to make.
