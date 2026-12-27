/* llama_bridge.cpp - offline chat inference on top of llama.cpp.
 *
 * This file is compiled unchanged for:
 *   - Android arm64-v8a / x86_64  (into libyoussef_llama.so, driven by JNI)
 *   - Linux x86_64                (into the yai_harness test binary)
 * so the numbers the harness prints come from the same inference path the
 * phone runs, not from a lookalike.
 */
#include "llama_bridge.h"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <mutex>
#include <string>
#include <vector>

#include "llama.h"

namespace {

void set_err(char * err, size_t errlen, const std::string & msg) {
    if (!err || errlen == 0) {
        return;
    }
    std::snprintf(err, errlen, "%s", msg.c_str());
}

double ms_since(const std::chrono::steady_clock::time_point & t0) {
    return std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
}

} // namespace

size_t yai_utf8_incomplete_tail(const char * s, size_t len) {
    if (!s || len == 0) {
        return 0;
    }
    const size_t max_back = std::min<size_t>(4, len);
    for (size_t back = 0; back < max_back; ++back) {
        const unsigned char c = (unsigned char) s[len - 1 - back];
        if ((c & 0x80) == 0) {
            return 0; // ASCII: the string ends on a boundary
        }
        if ((c & 0xC0) == 0xC0) {
            size_t need = 0;
            if ((c & 0xE0) == 0xC0)      need = 2;
            else if ((c & 0xF0) == 0xE0) need = 3;
            else if ((c & 0xF8) == 0xF0) need = 4;
            else return 0; // invalid lead byte, nothing sensible to hold back
            const size_t have = back + 1;
            return have < need ? have : 0;
        }
        // continuation byte: keep looking for its lead byte
    }
    return 0;
}

struct yai_session {
    llama_model *              model  = nullptr;
    llama_context *            ctx    = nullptr;
    const llama_vocab *        vocab  = nullptr;
    llama_batch_ext *          batch  = nullptr;
    std::string                chat_template;
    std::atomic<bool>          stop{false};
    std::mutex                 mu; // one generation at a time
    int32_t                    n_ctx    = 1024;
    int32_t                    n_batch  = 256;
    int32_t                    n_threads = 4;
    int32_t                    n_ctx_train = 1024;
};

static std::once_flag g_backend_once;

static void ensure_backend() {
    std::call_once(g_backend_once, []() { llama_backend_init(); });
}

yai_session * yai_load(const yai_load_params * p, char * err, size_t errlen) {
    if (!p || !p->model_path || p->model_path[0] == '\0') {
        set_err(err, errlen, "no model path given");
        return nullptr;
    }
    ensure_backend();

    llama_model_params mp = llama_model_default_params();
    mp.n_gpu_layers = p->n_gpu_layers;
    // mmap keeps the weights out of the app's private heap: a 470 MB Q4 file
    // does not need 470 MB of anonymous RAM on a 6 GB phone.
    mp.load_mode = LLAMA_LOAD_MODE_MMAP;

    llama_model * model = llama_model_load_from_file(p->model_path, mp);
    if (!model) {
        set_err(err, errlen, std::string("llama_model_load_from_file failed for ") + p->model_path);
        return nullptr;
    }

    const int32_t ctx_train = (int32_t) llama_model_n_ctx_train(model);
    int32_t want_ctx = p->n_ctx > 0 ? p->n_ctx : 1024;
    if (ctx_train > 0 && want_ctx > ctx_train) {
        want_ctx = ctx_train;
    }

    llama_context_params cp = llama_context_default_params();
    cp.n_ctx           = (uint32_t) want_ctx;
    cp.n_batch         = (uint32_t) (p->n_batch > 0 ? p->n_batch : 256);
    cp.n_ubatch        = cp.n_batch;
    cp.n_threads       = p->n_threads > 0 ? p->n_threads : 4;
    cp.n_threads_batch = cp.n_threads;
    cp.no_perf         = false;

    llama_context * ctx = llama_init_from_model(model, cp);
    if (!ctx) {
        llama_model_free(model);
        set_err(err, errlen, "llama_init_from_model failed");
        return nullptr;
    }

    yai_session * s = new yai_session();
    s->model       = model;
    s->ctx         = ctx;
    s->vocab       = llama_model_get_vocab(model);
    s->batch       = llama_batch_ext_init(ctx);
    s->n_ctx       = (int32_t) llama_n_ctx(ctx);
    s->n_batch     = (int32_t) cp.n_batch;
    s->n_threads   = cp.n_threads;
    s->n_ctx_train = ctx_train;
    const char * tmpl = llama_model_chat_template(model, nullptr);
    if (tmpl) {
        s->chat_template = tmpl;
    }
    if (!s->batch) {
        yai_free(s);
        set_err(err, errlen, "llama_batch_ext_init failed");
        return nullptr;
    }
    return s;
}

void yai_free(yai_session * s) {
    if (!s) {
        return;
    }
    if (s->batch) {
        llama_batch_ext_free(s->batch);
    }
    if (s->ctx) {
        llama_free(s->ctx);
    }
    if (s->model) {
        llama_model_free(s->model);
    }
    delete s;
}

void yai_cancel(yai_session * s) {
    if (s) {
        s->stop.store(true);
    }
}

void yai_describe(yai_session * s, char * buf, size_t buflen) {
    if (!buf || buflen == 0) {
        return;
    }
    if (!s || !s->model) {
        std::snprintf(buf, buflen, "no model");
        return;
    }
    char desc[256] = {0};
    llama_model_desc(s->model, desc, sizeof(desc));
    const uint64_t params = llama_model_n_params(s->model);
    std::snprintf(buf, buflen, "%s | %.0fM params | ctx %d (train %d) | threads %d",
                  desc,
                  (double) params / 1e6,
                  s->n_ctx,
                  s->n_ctx_train,
                  s->n_threads);
}

const char * yai_version(void) {
    return llama_version();
}

// Decode tokens in n_batch sized chunks starting at position pos0.
static bool decode_tokens(yai_session * s, const llama_token * toks, int32_t n, llama_pos pos0) {
    for (int32_t off = 0; off < n; off += s->n_batch) {
        const int32_t cnt = std::min(s->n_batch, n - off);
        llama_batch_ext_clear(s->batch);
        for (int32_t i = 0; i < cnt; ++i) {
            const int32_t idx = llama_batch_ext_add_token(s->batch, 0, toks[off + i]);
            if (idx < 0) {
                return false;
            }
            const llama_pos pos = pos0 + off + i;
            llama_batch_ext_set_pos(s->batch, idx, &pos);
        }
        llama_batch_ext_set_output_logits(s->batch, cnt - 1, true);
        if (llama_process(s->ctx, LLAMA_PROCESS_TYPE_DECODE, s->batch) != 0) {
            return false;
        }
        if (s->stop.load()) {
            return false;
        }
    }
    return true;
}

static std::string apply_template(const yai_session * s, const yai_msg * msgs, int32_t n_msgs,
                                  bool think) {
    std::vector<llama_chat_message> chat;
    chat.reserve((size_t) n_msgs);
    size_t total = 0;
    for (int32_t i = 0; i < n_msgs; ++i) {
        chat.push_back({msgs[i].role ? msgs[i].role : "user", msgs[i].content ? msgs[i].content : ""});
        total += std::strlen(chat.back().content) + 16;
    }

    const char * tmpl = s->chat_template.empty() ? nullptr : s->chat_template.c_str();
    std::vector<char> buf(std::max<size_t>(total * 2 + 512, 1024));
    int32_t n = llama_chat_apply_template(tmpl, chat.data(), chat.size(), true, buf.data(), (int32_t) buf.size());
    if (n > (int32_t) buf.size()) {
        buf.resize((size_t) n + 1);
        n = llama_chat_apply_template(tmpl, chat.data(), chat.size(), true, buf.data(), (int32_t) buf.size());
    }
    if (n >= 0) {
        std::string rendered(buf.data(), (size_t) n);
        // A reasoning model that is not asked to think gets an empty thinking
        // block instead of a budget: without it, it burns a hundred tokens
        // before it starts answering, and on a phone that is the whole answer.
        if (!think && s->chat_template.find("think") != std::string::npos) {
            rendered += " thinking\n\n</think>\n\n";
        }
        return rendered;
    }

    // Fallback for a GGUF with no chat template: plain ChatML, which is what
    // Qwen and most modern instruct models expect.
    std::string out;
    for (int32_t i = 0; i < n_msgs; ++i) {
        out += "<|im_start|>";
        out += (msgs[i].role ? msgs[i].role : "user");
        out += "\n";
        out += (msgs[i].content ? msgs[i].content : "");
        out += "<|im_end|>\n";
    }
    out += "<|im_start|>assistant\n";
    if (!think) {
        out += " thinking\n\n</think>\n\n";
    }
    return out;
}

int yai_generate_chat(yai_session * s,
                      const yai_msg * msgs, int32_t n_msgs,
                      int32_t max_tokens, float temperature, uint32_t seed,
                      yai_token_cb cb, void * user_data,
                      yai_stats * out, char * err, size_t errlen) {
    return yai_generate_chat_ex(s, msgs, n_msgs, max_tokens, temperature, seed,
                                nullptr, 1, cb, user_data, out, err, errlen);
}

int yai_generate_chat_ex(yai_session * s,
                         const yai_msg * msgs, int32_t n_msgs,
                         int32_t max_tokens, float temperature, uint32_t seed,
                         const char * grammar, int32_t think,
                         yai_token_cb cb, void * user_data,
                         yai_stats * out, char * err, size_t errlen) {
    if (out) {
        std::memset(out, 0, sizeof(*out));
    }
    if (!s || !s->ctx || !msgs || n_msgs <= 0) {
        set_err(err, errlen, "session not ready");
        return 2;
    }
    std::unique_lock<std::mutex> lock(s->mu, std::try_to_lock);
    if (!lock.owns_lock()) {
        set_err(err, errlen, "a generation is already running");
        return 2;
    }
    s->stop.store(false);

    if (max_tokens <= 0) {
        max_tokens = 128;
    }

    const std::string prompt = apply_template(s, msgs, n_msgs, think != 0);

    int32_t n_tok = -llama_tokenize(s->vocab, prompt.c_str(), prompt.size(), nullptr, 0, false, true);
    if (n_tok <= 0) {
        set_err(err, errlen, "tokenize failed");
        return 2;
    }
    std::vector<llama_token> toks((size_t) n_tok);
    if (llama_tokenize(s->vocab, prompt.c_str(), prompt.size(), toks.data(), n_tok, false, true) < 0) {
        set_err(err, errlen, "tokenize failed");
        return 2;
    }

    // Keep the tail of the prompt when it does not fit: the newest turn is
    // what matters most. The Java side trims history too; this is the net.
    const int32_t room = s->n_ctx - max_tokens - 8;
    if (room <= 0) {
        set_err(err, errlen, "context window too small for max_tokens");
        return 2;
    }
    if ((int32_t) toks.size() > room) {
        toks.erase(toks.begin(), toks.end() - room);
    }

    // Fresh KV cache for every turn: the Java side re-sends the conversation,
    // which keeps the code simple and avoids stale-prefix bugs.
    llama_memory_clear(llama_get_memory(s->ctx), true);

    auto sparams = llama_sampler_chain_default_params();
    sparams.no_perf = true;
    llama_sampler * smpl = llama_sampler_chain_init(sparams);
    // A grammar first: it masks every token the grammar cannot accept, so the
    // model cannot produce a plan the planner would have to reject.
    if (grammar != nullptr && grammar[0] != '\0') {
        llama_sampler * g = llama_sampler_init_grammar(s->vocab, grammar, "root");
        if (g == nullptr) {
            llama_sampler_free(smpl);
            set_err(err, errlen, "the grammar could not be parsed");
            return 2;
        }
        llama_sampler_chain_add(smpl, g);
    }
    if (temperature <= 0.01f) {
        llama_sampler_chain_add(smpl, llama_sampler_init_greedy());
    } else {
        // A repeat penalty is what keeps small models out of "ها ها، بس حسبيش حاجة"
        // loops; it must run before top-k/top-p so the whole vocab is still there.
        llama_sampler_chain_add(smpl, llama_sampler_init_penalties(
                llama_vocab_n_tokens(s->vocab), 64, 1.15f, 0.0f, 0.0f));
        llama_sampler_chain_add(smpl, llama_sampler_init_top_k(40));
        llama_sampler_chain_add(smpl, llama_sampler_init_top_p(0.90f, 1));
        llama_sampler_chain_add(smpl, llama_sampler_init_temp(temperature));
        llama_sampler_chain_add(smpl, llama_sampler_init_dist(seed));
    }

    const auto t_prompt0 = std::chrono::steady_clock::now();
    const bool ok_prompt = decode_tokens(s, toks.data(), (int32_t) toks.size(), 0);
    const double prompt_ms = ms_since(t_prompt0);
    if (!ok_prompt) {
        const bool was_stopped = s->stop.load();
        llama_sampler_free(smpl);
        if (was_stopped) {
            if (out) { out->cancelled = 1; out->prompt_ms = prompt_ms; out->n_prompt = (int32_t) toks.size(); }
            return 1;
        }
        set_err(err, errlen, "prompt evaluation failed");
        return 2;
    }

    int32_t n_gen = 0;
    int32_t n_pos = (int32_t) toks.size();
    int32_t rc = 0;
    std::string pending; // bytes not yet handed to the callback
    const auto t_gen0 = std::chrono::steady_clock::now();

    while (n_gen < max_tokens) {
        if (s->stop.load()) {
            rc = 1;
            break;
        }
        if (n_pos >= s->n_ctx) {
            if (out) { out->context_full = 1; }
            break;
        }
        const llama_token id = llama_sampler_sample(smpl, s->ctx, -1);
        if (llama_vocab_is_eog(s->vocab, id)) {
            break;
        }
        char piece[256];
        const int32_t n_piece = llama_token_to_piece(s->vocab, id, piece, (int32_t) sizeof(piece), 0, true);
        if (n_piece < 0) {
            break;
        }
        n_gen++;
        pending.append(piece, (size_t) n_piece);

        // Only hand over complete UTF-8: Arabic letters are 2 bytes and a
        // token boundary can fall between them.
        const size_t tail = yai_utf8_incomplete_tail(pending.data(), pending.size());
        if (pending.size() > tail) {
            const size_t emit_len = pending.size() - tail;
            if (cb) {
                const int stop_now = cb(pending.data(), (int32_t) emit_len, user_data);
                pending.erase(0, emit_len);
                if (stop_now) {
                    rc = 1;
                    break;
                }
            } else {
                pending.erase(0, emit_len);
            }
        }

        if (!decode_tokens(s, &id, 1, n_pos)) {
            if (s->stop.load()) {
                rc = 1;
            } else {
                set_err(err, errlen, "decode failed mid-generation");
                rc = 2;
            }
            break;
        }
        n_pos++;
    }

    if (!pending.empty() && cb && rc == 0) {
        cb(pending.data(), (int32_t) pending.size(), user_data);
    }

    const double gen_ms = ms_since(t_gen0);
    llama_sampler_free(smpl);

    if (out) {
        out->prompt_ms         = prompt_ms;
        out->gen_ms            = gen_ms;
        out->n_prompt          = (int32_t) toks.size();
        out->n_gen             = n_gen;
        out->cancelled         = rc == 1 ? 1 : 0;
        out->tokens_per_second = gen_ms > 0.0 ? (double) n_gen * 1000.0 / gen_ms : 0.0;
    }
    if (rc == 2 && err && err[0] == '\0') {
        set_err(err, errlen, "generation failed");
    }
    return rc;
}
