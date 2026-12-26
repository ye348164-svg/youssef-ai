/* test_harness.cpp - runs the exact inference path of the Android app on a
 * normal machine, so tokens/second can be measured honestly.
 * It is NOT a phone benchmark and must never be reported as one.
 */
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

#include "llama_bridge.h"

static int on_piece(const char * piece, int32_t len, void * ud) {
    fwrite(piece, 1, (size_t) len, stdout);
    fflush(stdout);
    (void) ud;
    return 0;
}

int main(int argc, char ** argv) {
    std::string model, sys = "أنت يوسف AI، مساعد ذكي بيشتغل على التليفون من غير إنترنت. رد بالعربي المصري وباختصار.";
    std::string user;
    int max_tokens = 96, threads = 4, n_ctx = 1024;
    float temp = 0.7f;

    for (int i = 1; i < argc; ++i) {
        const std::string a = argv[i];
        if (a == "-m" && i + 1 < argc)        { model = argv[++i]; }
        else if (a == "-n" && i + 1 < argc)   { max_tokens = std::atoi(argv[++i]); }
        else if (a == "-t" && i + 1 < argc)   { threads = std::atoi(argv[++i]); }
        else if (a == "-c" && i + 1 < argc)   { n_ctx = std::atoi(argv[++i]); }
        else if (a == "-temp" && i + 1 < argc){ temp = (float) std::atof(argv[++i]); }
        else if (a == "-sys" && i + 1 < argc) { sys = argv[++i]; }
        else if (a == "-p" && i + 1 < argc)   { user = argv[++i]; }
        else { std::fprintf(stderr, "unknown arg: %s\n", a.c_str()); return 2; }
    }
    if (model.empty() || user.empty()) {
        std::fprintf(stderr, "usage: yai_harness -m model.gguf -p \"prompt\" [-n 96] [-t 4] [-c 1024] [-temp 0.7] [-sys \"...\"]\n");
        return 2;
    }

    yai_load_params p;
    p.model_path   = model.c_str();
    p.n_ctx        = n_ctx;
    p.n_batch      = 256;
    p.n_threads    = threads;
    p.n_gpu_layers = 0;

    char err[512] = {0};
    std::fprintf(stderr, "loading %s ...\n", model.c_str());
    yai_session * s = yai_load(&p, err, sizeof(err));
    if (!s) {
        std::fprintf(stderr, "load failed: %s\n", err);
        return 1;
    }
    char desc[512] = {0};
    yai_describe(s, desc, sizeof(desc));
    std::fprintf(stderr, "llama.cpp %s | %s\n", yai_version(), desc);

    yai_msg msgs[2];
    msgs[0].role = "system"; msgs[0].content = sys.c_str();
    msgs[1].role = "user";   msgs[1].content = user.c_str();

    yai_stats st;
    std::fprintf(stderr, "--- reply ---\n");
    const int rc = yai_generate_chat(s, msgs, 2, max_tokens, temp, 1234u, on_piece, nullptr, &st, err, sizeof(err));
    std::printf("\n--- end ---\n");
    std::fprintf(stderr,
                 "STATS rc=%d prompt_tokens=%d prompt_ms=%.1f gen_tokens=%d gen_ms=%.1f tok_per_s=%.2f cancelled=%d\n",
                 rc, st.n_prompt, st.prompt_ms, st.n_gen, st.gen_ms, st.tokens_per_second, st.cancelled);
    if (rc == 2) {
        std::fprintf(stderr, "error: %s\n", err);
    }
    yai_free(s);
    return rc == 2 ? 1 : 0;
}
