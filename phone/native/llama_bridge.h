/* llama_bridge.h - the on-device inference surface used by the Android app
 * and by the x86_64 test harness.  Plain C ABI, no JNI here, so the exact
 * same code can be compiled for Linux and run in the harness.
 */
#ifndef YAI_LLAMA_BRIDGE_H
#define YAI_LLAMA_BRIDGE_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct yai_session yai_session;

typedef struct {
    const char * model_path; /* path to a .gguf file on the device           */
    int32_t n_ctx;           /* context window, 0 -> 1024                    */
    int32_t n_batch;         /* logical batch, 0 -> 256                      */
    int32_t n_threads;       /* CPU threads, 0 -> 4                          */
    int32_t n_gpu_layers;    /* 0 on a phone (no GPU backend is built in)    */
} yai_load_params;

typedef struct {
    const char * role;    /* "system", "user", "assistant" */
    const char * content;
} yai_msg;

typedef struct {
    double  prompt_ms;          /* time spent evaluating the prompt     */
    double  gen_ms;             /* time spent generating (after prompt)  */
    int32_t n_prompt;           /* prompt tokens evaluated               */
    int32_t n_gen;              /* tokens generated                      */
    double  tokens_per_second;  /* n_gen / gen_ms * 1000                 */
    int32_t cancelled;          /* 1 when the caller asked to stop       */
    int32_t context_full;       /* 1 when the context window ran out     */
} yai_stats;

/* Called for every complete UTF-8 piece as it is generated.
 * Return non-zero to stop generation immediately. */
typedef int (*yai_token_cb)(const char * piece, int32_t len, void * user_data);

/* Load a model. Returns NULL on failure and writes a message into err. */
yai_session * yai_load(const yai_load_params * p, char * err, size_t errlen);

void yai_free(yai_session * s);

/* Chat completion.  msgs is the full conversation (system first if wanted);
 * the model's own chat template from the GGUF metadata is applied, with a
 * ChatML fallback for GGUFs that carry no template.
 * Returns 0 on success, 1 when cancelled, 2 on error. */
int yai_generate_chat(yai_session * s,
                      const yai_msg * msgs, int32_t n_msgs,
                      int32_t max_tokens, float temperature, uint32_t seed,
                      yai_token_cb cb, void * user_data,
                      yai_stats * out, char * err, size_t errlen);

/* The phone's variant of yai_generate_chat: it also carries a GBNF grammar and
 * decides whether the model may think.  The grammar is what makes a plan
 * impossible to emit malformed; "think" off keeps a reasoning model from
 * spending its whole budget before it answers.
 *
 * grammar: a GBNF grammar string, or NULL/"" for no grammar.
 * think:   0 forces an empty reasoning block (a thinking model skips it),
 *          1 leaves the model's own template alone.
 * ondevice/ keeps the original yai_generate_chat; this copy only adds. */
int yai_generate_chat_ex(yai_session * s,
                         const yai_msg * msgs, int32_t n_msgs,
                         int32_t max_tokens, float temperature, uint32_t seed,
                         const char * grammar, int32_t think,
                         yai_token_cb cb, void * user_data,
                         yai_stats * out, char * err, size_t errlen);

/* Ask a running generation to stop. Safe to call from another thread. */
void yai_cancel(yai_session * s);

/* Human readable model description: name, quant, parameter count, ctx. */
void yai_describe(yai_session * s, char * buf, size_t buflen);

/* llama.cpp version string, e.g. "b7000-69018f9". */
const char * yai_version(void);

/* Bytes at the end of s that form an incomplete UTF-8 sequence (0 if the
 * string ends on a character boundary).  Used to keep streaming pieces
 * valid before they cross into Java, where invalid UTF-8 is not allowed. */
size_t yai_utf8_incomplete_tail(const char * s, size_t len);

#ifdef __cplusplus
}
#endif
#endif /* YAI_LLAMA_BRIDGE_H */
