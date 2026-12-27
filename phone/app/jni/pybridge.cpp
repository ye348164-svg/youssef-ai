/* pybridge.cpp - start CPython inside the Android app's own process.
 *
 * The backend is not a separate server the app connects to: it is this process.
 * This file configures the interpreter explicitly (home, environment, argv),
 * writes every step it takes into the app's own log, and runs bootstrap.py. If
 * the interpreter will not start, the reason Python gives is what the UI shows,
 * not a generic sentence.
 *
 * The first phone run reported "the interpreter did not start" and nothing else,
 * because this file initialised CPython with a null config and threw away
 * PyStatus. That is fixed here: the config is built, the home is set by value,
 * and status.err_msg goes to the log and to the banner.
 */
#include <jni.h>
#include <Python.h>

#include <cstdarg>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <string>

namespace {

char g_error[8192];
FILE * g_log = nullptr;

void log_line(const char * fmt, ...) {
    if (g_log == nullptr) {
        return;
    }
    std::time_t now = std::time(nullptr);
    std::tm tm_buf{};
    localtime_r(&now, &tm_buf);
    char stamp[32];
    std::strftime(stamp, sizeof(stamp), "%H:%M:%S", &tm_buf);
    std::fprintf(g_log, "[%s] ", stamp);
    va_list args;
    va_start(args, fmt);
    std::vfprintf(g_log, fmt, args);
    va_end(args);
    std::fputc('\n', g_log);
    std::fflush(g_log);
}

void set_error(const char * text) {
    std::snprintf(g_error, sizeof(g_error), "%s", text ? text : "");
}

void capture_python_error(const char * where) {
    if (!PyErr_Occurred()) {
        set_error("");
        return;
    }
    PyObject * type = nullptr;
    PyObject * value = nullptr;
    PyObject * traceback = nullptr;
    PyErr_Fetch(&type, &value, &traceback);
    PyErr_NormalizeException(&type, &value, &traceback);
    std::string text;
    if (traceback != nullptr) {
        PyObject * joined = PyObject_CallMethod(traceback, "format", nullptr);
        if (joined != nullptr) {
            const char * utf8 = PyUnicode_AsUTF8(joined);
            if (utf8 != nullptr) {
                text = utf8;
            }
            Py_DECREF(joined);
        }
    }
    if (text.empty() && value != nullptr) {
        PyObject * str = PyObject_Str(value);
        if (str != nullptr) {
            const char * utf8 = PyUnicode_AsUTF8(str);
            if (utf8 != nullptr) {
                text = utf8;
            }
            Py_DECREF(str);
        }
    }
    Py_XDECREF(type);
    Py_XDECREF(value);
    Py_XDECREF(traceback);
    set_error(text.c_str());
    log_line("python raised in %s:", where);
    std::fprintf(g_log, "%s\n", text.c_str());
    std::fflush(g_log);
}

/* Every script and self-test line runs in a dict this file builds itself.
 * PyEval_GetGlobals() is NULL when nothing is running yet, and CPython answers
 * a NULL globals with "globals must be a real dict" - which is exactly what the
 * first phone run reported. A script also needs __file__ (bootstrap.py reads it
 * to find the app tree) and __name__ __main__, so they are set here. */
PyObject * new_globals(const char * filename) {
    PyObject * globals = PyDict_New();
    if (globals == nullptr) {
        return nullptr;
    }
    PyObject * builtins = PyEval_GetBuiltins();
    if (builtins == nullptr) {
        builtins = PyImport_ImportModule("builtins");
        if (builtins != nullptr) {
            PyDict_SetItemString(globals, "__builtins__", builtins);
            Py_DECREF(builtins);
        } else {
            PyErr_Clear();
        }
    } else {
        PyDict_SetItemString(globals, "__builtins__", builtins);
    }
    PyObject * name = PyUnicode_FromString("__main__");
    if (name != nullptr) {
        PyDict_SetItemString(globals, "__name__", name);
        Py_DECREF(name);
    }
    if (filename != nullptr) {
        PyObject * file = PyUnicode_FromString(filename);
        if (file != nullptr) {
            PyDict_SetItemString(globals, "__file__", file);
            Py_DECREF(file);
        }
    }
    Py_INCREF(Py_None);
    PyDict_SetItemString(globals, "__package__", Py_None);
    PyDict_SetItemString(globals, "__spec__", Py_None);
    PyDict_SetItemString(globals, "__loader__", Py_None);
    Py_DECREF(Py_None);
    if (PyErr_Occurred()) {
        Py_DECREF(globals);
        return nullptr;
    }
    return globals;
}

/* Log what the interpreter believes about itself, so a wrong home or a missing
 * stdlib is visible in the log instead of inferred from a failure. */
void log_interpreter_state() {
    PyObject * sys = PyImport_ImportModule("sys");
    if (sys == nullptr) {
        PyErr_Clear();
        log_line("could not import sys after initialisation");
        return;
    }
    const char * names[] = {"version", "executable", "prefix", "base_prefix", nullptr};
    for (int i = 0; names[i] != nullptr; ++i) {
        PyObject * value = PyObject_GetAttrString(sys, names[i]);
        if (value != nullptr) {
            const char * text = PyUnicode_AsUTF8(value);
            log_line("sys.%s = %s", names[i], text ? text : "?");
            Py_DECREF(value);
        } else {
            PyErr_Clear();
        }
    }
    PyObject * path = PyObject_GetAttrString(sys, "path");
    if (path != nullptr) {
        PyObject * repr = PyObject_Repr(path);
        if (repr != nullptr) {
            const char * text = PyUnicode_AsUTF8(repr);
            log_line("sys.path = %s", text ? text : "?");
            Py_DECREF(repr);
        }
        Py_DECREF(path);
    } else {
        PyErr_Clear();
    }
    Py_DECREF(sys);
}

/* The self-test the phone needed: one line per import, and the first one that
 * fails says which module and why. It runs before the server, so a broken tree
 * is a readable line rather than a server that never answers. */
bool self_test() {
    log_line("self-test: interpreter is up, checking what the app needs");
    const char * checks[] = {
        "import sys, os; print('self-test: os ok', os.getcwd(), flush=True)",
        "import sqlite3; print('self-test: sqlite3 ok', sqlite3.sqlite_version, flush=True)",
        "import ssl; print('self-test: ssl module ok ->', getattr(ssl, 'OPENSSL_VERSION', '?'), flush=True)",
        "import json, hashlib, threading, asyncio; print('self-test: stdlib core ok', flush=True)",
        "import fastapi, starlette, pydantic, httpx, uvicorn; print('self-test: web stack ok', "
        "fastapi.__version__, pydantic.VERSION, httpx.__version__, flush=True)",
        "import youssef_llama; print('self-test: model module ok', youssef_llama.version(), flush=True)",
        nullptr,
    };
    for (int i = 0; checks[i] != nullptr; ++i) {
        PyObject * globals = new_globals("<self-test>");
        if (globals == nullptr) {
            capture_python_error("building the self-test globals");
            std::fprintf(g_log, "self-test FAILED: no globals dict for: %s\n", checks[i]);
            std::fflush(g_log);
            return false;
        }
        PyObject * result = PyRun_String(checks[i], Py_file_input, globals, globals);
        Py_DECREF(globals);
        if (result == nullptr) {
            capture_python_error(checks[i]);
            std::fprintf(g_log, "self-test FAILED at: %s\n", checks[i]);
            std::fflush(g_log);
            return false;
        }
        Py_DECREF(result);
    }
    log_line("self-test: all checks passed");
    return true;
}

}  // namespace

extern "C" {

JNIEXPORT jstring JNICALL
Java_com_youssefai_phone_PyBridge_lastError(JNIEnv * env, jclass) {
    return env->NewStringUTF(g_error);
}

/* Returns 0 when bootstrap.py ran to completion, 1 when Python raised, 2 when the
 * interpreter itself could not start, and 3 when a startup self-test failed. */
JNIEXPORT jint JNICALL
Java_com_youssefai_phone_PyBridge_start(JNIEnv * env, jclass, jstring python_home,
                                        jstring script_path, jstring log_path,
                                        jstring native_libs) {
    const char * home = env->GetStringUTFChars(python_home, nullptr);
    const char * script = env->GetStringUTFChars(script_path, nullptr);
    const char * log = env->GetStringUTFChars(log_path, nullptr);
    const char * libs = native_libs ? env->GetStringUTFChars(native_libs, nullptr) : nullptr;

    if (log != nullptr && log[0] != '\0') {
        g_log = std::fopen(log, "a");
    }
    log_line("=== pybridge start ===");
    log_line("PYTHONHOME=%s", home ? home : "(null)");
    log_line("script=%s", script ? script : "(null)");
    log_line("native libraries=%s", libs ? libs : "(null)");

    if (home == nullptr || script == nullptr) {
        set_error("the app passed no interpreter home or no script");
        return 2;
    }
    setenv("PYTHONHOME", home, 1);
    if (libs != nullptr) {
        // The only directory Android lets this app dlopen from. bootstrap.py reads
        // it and installs the finder that maps a module name to lib<name>.so.
        setenv("PHONE_NATIVE_LIBS", libs, 1);
    }
    setenv("PYTHONUNBUFFERED", "1", 1);
    setenv("PYTHONDONTWRITEBYTECODE", "1", 1);

    /* Everything Python prints goes to the same log. */
    if (g_log != nullptr) {
        std::fflush(g_log);
        std::freopen(log, "a", stdout);
        std::freopen(log, "a", stderr);
    }

    PyPreConfig pre;
    PyPreConfig_InitPythonConfig(&pre);
    pre.utf8_mode = 1;
    PyStatus status = Py_PreInitialize(&pre);
    if (PyStatus_Exception(status)) {
        char detail[512];
        std::snprintf(detail, sizeof(detail), "pre-init failed: %s",
                      status.err_msg ? status.err_msg : "no reason given");
        log_line("%s", detail);
        set_error(detail);
        env->ReleaseStringUTFChars(python_home, home);
        env->ReleaseStringUTFChars(script_path, script);
        env->ReleaseStringUTFChars(log_path, log);
        if (libs != nullptr) env->ReleaseStringUTFChars(native_libs, libs);
        return 2;
    }

    PyConfig config;
    PyConfig_InitPythonConfig(&config);
    config.parse_argv = 0;
    config.isolated = 0;
    config.use_environment = 1;
    config.write_bytecode = 0;

    wchar_t * wide_home = Py_DecodeLocale(home, nullptr);
    if (wide_home == nullptr) {
        log_line("could not decode the home path");
        set_error("the interpreter home path could not be decoded");
        PyConfig_Clear(&config);
        env->ReleaseStringUTFChars(python_home, home);
        env->ReleaseStringUTFChars(script_path, script);
        env->ReleaseStringUTFChars(log_path, log);
        if (libs != nullptr) env->ReleaseStringUTFChars(native_libs, libs);
        return 2;
    }
    PyStatus home_status = PyConfig_SetString(&config, &config.home, wide_home);
    if (PyStatus_Exception(home_status)) {
        log_line("setting the home failed: %s", home_status.err_msg ? home_status.err_msg : "?");
    }
    PyMem_RawFree(wide_home);

    /* Without a program name CPython leaves sys.executable empty, and code that
     * asks for it gets '' instead of a path. Name the interpreter the app ships
     * inside its own tree so sys.executable and sys.prefix agree. */
    {
        std::string exe = std::string(home) + "/bin/python3.13";
        wchar_t * wide_exe = Py_DecodeLocale(exe.c_str(), nullptr);
        if (wide_exe != nullptr) {
            PyStatus exe_status = PyConfig_SetString(&config, &config.program_name, wide_exe);
            if (!PyStatus_Exception(exe_status)) {
                PyConfig_SetString(&config, &config.executable, wide_exe);
            }
            PyMem_RawFree(wide_exe);
        }
        char * argv[] = { const_cast<char *>(script), nullptr };
        PyStatus argv_status = PyConfig_SetBytesArgv(&config, 1, argv);
        if (PyStatus_Exception(argv_status)) {
            log_line("could not set sys.argv: %s", argv_status.err_msg ? argv_status.err_msg : "?");
        }
    }

    status = Py_InitializeFromConfig(&config);
    PyConfig_Clear(&config);
    if (PyStatus_Exception(status)) {
        char detail[1024];
        std::snprintf(detail, sizeof(detail), "the interpreter did not start: %s (%s)",
                      status.err_msg ? status.err_msg : "no reason given",
                      status.func ? status.func : "no function");
        log_line("%s", detail);
        set_error(detail);
        env->ReleaseStringUTFChars(python_home, home);
        env->ReleaseStringUTFChars(script_path, script);
        env->ReleaseStringUTFChars(log_path, log);
        if (libs != nullptr) env->ReleaseStringUTFChars(native_libs, libs);
        return 2;
    }
    log_line("interpreter initialised");
    log_interpreter_state();

    if (!self_test()) {
        /* The self-test already reported which import failed. capture_python_error
         * clears the exception, so the return value - not PyErr_Occurred - decides. */
        env->ReleaseStringUTFChars(python_home, home);
        env->ReleaseStringUTFChars(script_path, script);
        env->ReleaseStringUTFChars(log_path, log);
        if (libs != nullptr) env->ReleaseStringUTFChars(native_libs, libs);
        return 3;
    }

    FILE * file = std::fopen(script, "r");
    int result = 0;
    if (file == nullptr) {
        set_error("bootstrap.py is missing from the unpacked app");
        log_line("bootstrap.py is missing: %s", script);
        result = 2;
    } else {
        log_line("running %s", script);
        PyObject * globals = new_globals(script);
        if (globals == nullptr) {
            std::fclose(file);
            capture_python_error("building the globals for bootstrap.py");
            result = 1;
        } else {
            PyObject * outcome = PyRun_FileExFlags(file, script, Py_file_input, globals, nullptr, 1, nullptr);
            Py_DECREF(globals);
            if (outcome == nullptr) {
                capture_python_error("bootstrap.py");
                result = 1;
            } else {
                Py_DECREF(outcome);
                set_error("");
            }
        }
    }
    log_line("=== pybridge exit %d ===", result);

    env->ReleaseStringUTFChars(python_home, home);
    env->ReleaseStringUTFChars(script_path, script);
    env->ReleaseStringUTFChars(log_path, log);
    if (libs != nullptr) env->ReleaseStringUTFChars(native_libs, libs);
    return result;
}

}  // namespace
