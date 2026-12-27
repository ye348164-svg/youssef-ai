package com.youssefai.ondevice;

/** Thin Java side of the native llama.cpp bridge. Nothing here talks to a network. */
public final class LlamaBridge {

    static {
        System.loadLibrary("youssef_llama");
    }

    /** Receives tokens as they are generated, already valid UTF-8. */
    public interface TokenSink {
        void onToken(String piece);
    }

    private LlamaBridge() {}

    /** Loads a .gguf file. Returns a handle, or 0 with err[0] set. */
    public static native long nativeLoad(String path, int nCtx, int nThreads, String[] err);

    public static native void nativeFree(long handle);

    /** Asks a running generation to stop. Callable from any thread. */
    public static native void nativeCancel(long handle);

    /**
     * Runs one turn. stats receives {promptMs, genMs, nPrompt, nGen, tokPerSec, cancelled, contextFull}.
     * Returns the full reply text, or null with err[0] set.
     */
    public static native String nativeGenerate(long handle, String[] roles, String[] contents,
                                               int maxTokens, float temperature, int seed,
                                               TokenSink sink, float[] stats, String[] err);

    public static native String nativeDescribe(long handle);

    public static native String nativeVersion();
}
