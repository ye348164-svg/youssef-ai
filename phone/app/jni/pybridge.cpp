/* pybridge.cpp - start CPython inside the Android app's own process.
 *
 * The backend is not a separate server the app connects to: it is this process.
 * This file sets PYTHONHOME to the unpacked interpreter, runs bootstrap.py in a
 * background thread, and keeps Python's own output (and any exception) in a log
 * the UI can read, so a failure on the phone is visible instead of a blank
 * screen.
 */
#include <jni.h>
#include <Python.h>

#include <cstdio>
#include <cstring>
#include <string>

namespace {

char g_error[8192];

void set_error(const char * text) {
    std::snprintf(g_error, sizeof(g_error), "%s", text ? text : "");
}

/* Keep the text of whatever Python raised, with its traceback. */
void capture_python_error() {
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
}

}  // namespace

extern "C" {

JNIEXPORT jstring JNICALL
Java_com_youssefai_phone_PyBridge_lastError(JNIEnv * env, jclass) {
    return env->NewStringUTF(g_error);
}

/* Returns 0 when bootstrap.py ran to completion, 1 when Python raised, and 2
 * when the interpreter itself could not start. */
JNIEXPORT jint JNICALL
Java_com_youssefai_phone_PyBridge_start(JNIEnv * env, jclass, jstring python_home,
                                        jstring script_path, jstring log_path) {
    const char * home = env->GetStringUTFChars(python_home, nullptr);
    const char * script = env->GetStringUTFChars(script_path, nullptr);
    const char * log = env->GetStringUTFChars(log_path, nullptr);

    setenv("PYTHONHOME", home, 1);
    setenv("PYTHONUNBUFFERED", "1", 1);
    setenv("PYTHONDONTWRITEBYTECODE", "1", 1);

    /* Everything Python prints goes to the app's own log file. */
    if (log != nullptr && log[0] != '\0') {
        std::freopen(log, "a", stdout);
        std::freopen(log, "a", stderr);
    }

    PyStatus status = Py_InitializeFromConfig(nullptr);
    if (PyStatus_Exception(status)) {
        set_error(PyStatus_IsExit(status) ? "the interpreter asked to exit" : "the interpreter did not start");
        env->ReleaseStringUTFChars(python_home, home);
        env->ReleaseStringUTFChars(script_path, script);
        env->ReleaseStringUTFChars(log_path, log);
        return 2;
    }

    FILE * file = std::fopen(script, "r");
    int result = 0;
    if (file == nullptr) {
        set_error("bootstrap.py is missing from the unpacked app");
        result = 2;
    } else {
        PyObject * main_module = PyImport_AddModule("__main__");
        PyObject * globals = main_module ? PyModule_GetDict(main_module) : nullptr;
        PyObject * outcome = PyRun_FileExFlags(file, script, Py_file_input, globals, globals, 1, nullptr);
        if (outcome == nullptr) {
            capture_python_error();
            result = 1;
        } else {
            Py_DECREF(outcome);
            set_error("");
        }
    }

    env->ReleaseStringUTFChars(python_home, home);
    env->ReleaseStringUTFChars(script_path, script);
    env->ReleaseStringUTFChars(log_path, log);
    return result;
}

}  // namespace
