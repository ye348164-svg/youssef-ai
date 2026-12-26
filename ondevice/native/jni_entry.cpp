/* jni_entry.cpp - the thin JNI skin over llama_bridge.
 * Only this file knows about Java; the inference itself lives in
 * llama_bridge.cpp so the Linux harness runs the identical code path.
 */
#include <jni.h>

#include <string>
#include <vector>

#include "llama_bridge.h"

namespace {

void set_java_string(JNIEnv * env, jobjectArray arr, jint idx, const std::string & value) {
    if (!arr) {
        return;
    }
    jstring js = env->NewStringUTF(value.c_str());
    if (js) {
        env->SetObjectArrayElement(arr, idx, js);
        env->DeleteLocalRef(js);
    }
}

struct SinkCtx {
    JNIEnv *    env    = nullptr;
    jobject     sink   = nullptr;
    jmethodID   on_token = nullptr;
    std::string pending; // bytes held back until the UTF-8 sequence completes
    std::string all;
};

int sink_cb(const char * piece, int32_t len, void * ud) {
    SinkCtx * s = static_cast<SinkCtx *>(ud);
    s->all.append(piece, (size_t) len);
    s->pending.append(piece, (size_t) len);

    const size_t tail = yai_utf8_incomplete_tail(s->pending.data(), s->pending.size());
    if (s->pending.size() <= tail) {
        return 0;
    }
    const std::string emit = s->pending.substr(0, s->pending.size() - tail);
    s->pending.erase(0, s->pending.size() - tail);

    jstring js = s->env->NewStringUTF(emit.c_str());
    if (!js) {
        return 1; // out of memory: stop rather than spin
    }
    s->env->CallVoidMethod(s->sink, s->on_token, js);
    s->env->DeleteLocalRef(js);
    if (s->env->ExceptionCheck()) {
        s->env->ExceptionClear();
        return 1;
    }
    return 0;
}

} // namespace

extern "C" {

JNIEXPORT jint JNICALL JNI_OnLoad(JavaVM *, void *) {
    return JNI_VERSION_1_6;
}

JNIEXPORT jstring JNICALL
Java_com_youssefai_ondevice_LlamaBridge_nativeVersion(JNIEnv * env, jclass) {
    return env->NewStringUTF(yai_version());
}

JNIEXPORT jlong JNICALL
Java_com_youssefai_ondevice_LlamaBridge_nativeLoad(JNIEnv * env, jclass,
                                                  jstring path, jint n_ctx, jint n_threads,
                                                  jobjectArray err) {
    const char * cpath = path ? env->GetStringUTFChars(path, nullptr) : nullptr;
    yai_load_params p;
    p.model_path   = cpath;
    p.n_ctx        = n_ctx;
    p.n_batch      = 256;
    p.n_threads    = n_threads;
    p.n_gpu_layers = 0;

    char errbuf[512] = {0};
    yai_session * s = yai_load(&p, errbuf, sizeof(errbuf));

    if (cpath) {
        env->ReleaseStringUTFChars(path, cpath);
    }
    if (!s) {
        set_java_string(env, err, 0, errbuf[0] ? std::string(errbuf) : std::string("model load failed"));
        return 0;
    }
    return (jlong) (intptr_t) s;
}

JNIEXPORT void JNICALL
Java_com_youssefai_ondevice_LlamaBridge_nativeFree(JNIEnv *, jclass, jlong h) {
    yai_free(reinterpret_cast<yai_session *>((intptr_t) h));
}

JNIEXPORT void JNICALL
Java_com_youssefai_ondevice_LlamaBridge_nativeCancel(JNIEnv *, jclass, jlong h) {
    yai_cancel(reinterpret_cast<yai_session *>((intptr_t) h));
}

JNIEXPORT jstring JNICALL
Java_com_youssefai_ondevice_LlamaBridge_nativeDescribe(JNIEnv * env, jclass, jlong h) {
    char buf[512] = {0};
    yai_describe(reinterpret_cast<yai_session *>((intptr_t) h), buf, sizeof(buf));
    return env->NewStringUTF(buf);
}

JNIEXPORT jstring JNICALL
Java_com_youssefai_ondevice_LlamaBridge_nativeGenerate(JNIEnv * env, jclass, jlong h,
                                                      jobjectArray roles, jobjectArray contents,
                                                      jint max_tokens, jfloat temperature, jint seed,
                                                      jobject sink, jfloatArray stats, jobjectArray err) {
    yai_session * s = reinterpret_cast<yai_session *>((intptr_t) h);
    if (!s) {
        set_java_string(env, err, 0, "no session");
        return nullptr;
    }
    const jsize n = roles ? env->GetArrayLength(roles) : 0;
    if (n <= 0 || !contents) {
        set_java_string(env, err, 0, "empty conversation");
        return nullptr;
    }

    std::vector<std::string> role_store((size_t) n);
    std::vector<std::string> content_store((size_t) n);
    std::vector<yai_msg> msgs((size_t) n);
    for (jsize i = 0; i < n; ++i) {
        jstring jr = (jstring) env->GetObjectArrayElement(roles, i);
        jstring jc = (jstring) env->GetObjectArrayElement(contents, i);
        const char * cr = jr ? env->GetStringUTFChars(jr, nullptr) : "";
        const char * cc = jc ? env->GetStringUTFChars(jc, nullptr) : "";
        role_store[(size_t) i]    = cr ? cr : "";
        content_store[(size_t) i] = cc ? cc : "";
        if (jr) { env->ReleaseStringUTFChars(jr, cr); }
        if (jc) { env->ReleaseStringUTFChars(jc, cc); }
        if (jr) { env->DeleteLocalRef(jr); }
        if (jc) { env->DeleteLocalRef(jc); }
        msgs[(size_t) i].role    = role_store[(size_t) i].c_str();
        msgs[(size_t) i].content = content_store[(size_t) i].c_str();
    }

    SinkCtx ctx;
    ctx.env = env;
    ctx.sink = sink;
    ctx.on_token = nullptr;
    if (sink) {
        jclass cls = env->GetObjectClass(sink);
        ctx.on_token = env->GetMethodID(cls, "onToken", "(Ljava/lang/String;)V");
        env->DeleteLocalRef(cls);
        if (!ctx.on_token) {
            set_java_string(env, err, 0, "TokenSink.onToken missing");
            return nullptr;
        }
    }

    char errbuf[512] = {0};
    yai_stats st;
    const int rc = yai_generate_chat(s, msgs.data(), (int32_t) n,
                                     max_tokens, (float) temperature, (uint32_t) seed,
                                     sink ? sink_cb : nullptr, &ctx, &st, errbuf, sizeof(errbuf));

    if (stats) {
        const jfloat vals[7] = {
            (jfloat) st.prompt_ms,
            (jfloat) st.gen_ms,
            (jfloat) st.n_prompt,
            (jfloat) st.n_gen,
            (jfloat) st.tokens_per_second,
            (jfloat) st.cancelled,
            (jfloat) st.context_full,
        };
        env->SetFloatArrayRegion(stats, 0, 7, vals);
    }
    if (rc == 2) {
        set_java_string(env, err, 0, errbuf[0] ? std::string(errbuf) : std::string("generation failed"));
        return nullptr;
    }
    if (!ctx.pending.empty()) {
        ctx.all += ctx.pending;
        ctx.pending.clear();
    }
    return env->NewStringUTF(ctx.all.c_str());
}

} // extern "C"
