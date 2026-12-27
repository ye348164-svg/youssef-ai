package com.youssefai.phone;

/** The two calls Java makes into the embedded interpreter. */
public final class PyBridge {
    static {
        System.loadLibrary("pybridge");
    }

    private PyBridge() {
    }

    /**
     * Run bootstrap.py in this process.
     *
     * @return 0 when it ran, 1 when Python raised, 2 when the interpreter could not start.
     */
    public static native int start(String pythonHome, String scriptPath, String logPath,
                                   String nativeLibraryDir, String dataDir);

    /** The traceback of the last failure, or an empty string. */
    public static native String lastError();
}
