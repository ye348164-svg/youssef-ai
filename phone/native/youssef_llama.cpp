/* youssef_llama.c - the CPython extension that puts the on-device model inside
 * the phone backend's own process.
 *
 * It is a thin skin over llama_bridge.cpp (the same file ondevice/ uses), so the
 * inference code, the chat template and the sampling are identical to what was
 * measured in ondevice/MODELS.md.  Nothing here knows about Java, HTTP or
 * Android: the backend imports this module and calls it like any other module.
 *
 * The GIL is released while the model generates.  Without that the HTTP server
 * and the asyncio loop would freeze for the whole answer, and a 3B model on a
 * phone takes minutes.  The token callback takes the GIL back for the moment it
 * calls into Python, so streaming still works.
 */
#define PY_SSIZE_T_CLEAN
#include <Python.h>

#include <cstring>
#include <string>
#include <vector>

#include "llama_bridge.h"

typedef struct {
    PyObject_HEAD
    yai_session * session;
    PyObject * model_path;
} Session;

static PyObject * bridge_error;   /* the exception this module raises */

/* --------------------------------------------------------------- callbacks */
typedef struct {
    PyObject * callback;   /* borrowed: a Python callable, or NULL        */
    int        stopped;    /* 1 once Python asked us to stop              */
    std::string error;     /* the text of the exception Python raised     */
} CallbackCtx;

static int token_cb(const char * piece, int32_t len, void * user_data) {
    CallbackCtx * ctx = static_cast<CallbackCtx *>(user_data);
    if (!ctx->callback || ctx->callback == Py_None) {
        return 0;
    }
    PyGILState_STATE gil = PyGILState_Ensure();
    int stop = 0;
    PyObject * text = PyUnicode_DecodeUTF8(piece, (Py_ssize_t) len, "replace");
    if (text == NULL) {
        PyErr_Clear();
        stop = 1;
    } else {
        PyObject * result = PyObject_CallFunctionObjArgs(ctx->callback, text, NULL);
        Py_DECREF(text);
        if (result == NULL) {
            if (ctx->error.empty()) {
                PyObject * type = NULL, * value = NULL, * tb = NULL;
                PyErr_Fetch(&type, &value, &tb);
                PyErr_NormalizeException(&type, &value, &tb);
                if (value != NULL) {
                    PyObject * str = PyObject_Str(value);
                    if (str != NULL) {
                        const char * utf8 = PyUnicode_AsUTF8(str);
                        if (utf8 != NULL) {
                            ctx->error = utf8;
                        }
                        Py_DECREF(str);
                    }
                }
                Py_XDECREF(type);
                Py_XDECREF(value);
                Py_XDECREF(tb);
            }
            stop = 1;
        } else {
            /* A callback that returns exactly False asks for a stop, the same
             * way the Java sink does.  Anything else keeps generating. */
            stop = (result == Py_False) ? 1 : 0;
            Py_DECREF(result);
        }
    }
    PyGILState_Release(gil);
    if (stop) {
        ctx->stopped = 1;
    }
    return stop;
}

/* ---------------------------------------------------------------- Session */
static void Session_dealloc(Session * self) {
    if (self->session != NULL) {
        yai_free(self->session);
        self->session = NULL;
    }
    Py_XDECREF(self->model_path);
    Py_TYPE(self)->tp_free((PyObject *) self);
}

static PyObject * Session_new(PyTypeObject * type, PyObject * args, PyObject * kwargs) {
    Session * self = (Session *) type->tp_alloc(type, 0);
    if (self != NULL) {
        self->session = NULL;
        self->model_path = NULL;
    }
    return (PyObject *) self;
}

static int Session_init(Session * self, PyObject * args, PyObject * kwargs) {
    static const char * kwlist[] = {"model_path", "n_ctx", "n_threads", "n_batch", NULL};
    const char * model_path = NULL;
    int n_ctx = 0;
    int n_threads = 0;
    int n_batch = 0;
    if (!PyArg_ParseTupleAndKeywords(args, kwargs, "s|iii", (char **) kwlist,
                                     &model_path, &n_ctx, &n_threads, &n_batch)) {
        return -1;
    }
    if (self->session != NULL) {
        yai_free(self->session);
        self->session = NULL;
    }
    yai_load_params p;
    p.model_path = model_path;
    p.n_ctx = n_ctx;
    p.n_batch = n_batch;
    p.n_threads = n_threads;
    p.n_gpu_layers = 0;

    char err[512];
    err[0] = '\0';
    yai_session * session = NULL;
    Py_BEGIN_ALLOW_THREADS
    session = yai_load(&p, err, sizeof(err));
    Py_END_ALLOW_THREADS

    if (session == NULL) {
        PyErr_Format(bridge_error, "%s", err[0] ? err : "the model could not be loaded");
        return -1;
    }
    self->session = session;
    Py_XSETREF(self->model_path, PyUnicode_FromString(model_path));
    return 0;
}

static PyObject * Session_describe(Session * self, PyObject *) {
    if (self->session == NULL) {
        PyErr_SetString(bridge_error, "the session has no model");
        return NULL;
    }
    char buf[256];
    buf[0] = '\0';
    yai_describe(self->session, buf, sizeof(buf));
    return PyUnicode_DecodeUTF8(buf, (Py_ssize_t) strlen(buf), "replace");
}

static PyObject * Session_cancel(Session * self, PyObject *) {
    if (self->session != NULL) {
        yai_cancel(self->session);
    }
    Py_RETURN_NONE;
}

static PyObject * Session_generate(Session * self, PyObject * args, PyObject * kwargs) {
    static const char * kwlist[] = {"messages", "max_tokens", "temperature", "seed", "on_token",
                                    "grammar", "think", NULL};
    PyObject * messages = NULL;
    int max_tokens = 256;
    float temperature = 0.3f;
    unsigned long seed = 0;
    PyObject * on_token = Py_None;
    const char * grammar = NULL;
    int think = 1;

    if (!PyArg_ParseTupleAndKeywords(args, kwargs, "O|ifkOzi", (char **) kwlist,
                                     &messages, &max_tokens, &temperature, &seed, &on_token,
                                     &grammar, &think)) {
        return NULL;
    }
    if (self->session == NULL) {
        PyErr_SetString(bridge_error, "the session has no model");
        return NULL;
    }
    if (on_token != Py_None && !PyCallable_Check(on_token)) {
        PyErr_SetString(PyExc_TypeError, "on_token must be callable or None");
        return NULL;
    }

    /* messages: a sequence of (role, content) pairs.  Everything is copied into
     * C strings up front, so the Python objects can be released before the
     * model starts and no reference is held across a released GIL. */
    PyObject * seq = PySequence_Fast(messages, "messages must be a sequence of (role, content)");
    if (seq == NULL) {
        return NULL;
    }
    Py_ssize_t n_msgs = PySequence_Fast_GET_SIZE(seq);
    std::vector<std::string> roles;
    std::vector<std::string> contents;
    roles.reserve((size_t) n_msgs);
    contents.reserve((size_t) n_msgs);
    for (Py_ssize_t i = 0; i < n_msgs; i++) {
        PyObject * item = PySequence_Fast_GET_ITEM(seq, i);
        PyObject * pair = PySequence_Fast(item, "each message must be a (role, content) pair");
        if (pair == NULL) {
            Py_DECREF(seq);
            return NULL;
        }
        if (PySequence_Fast_GET_SIZE(pair) != 2) {
            Py_DECREF(pair);
            Py_DECREF(seq);
            PyErr_SetString(PyExc_ValueError, "each message must be a (role, content) pair");
            return NULL;
        }
        PyObject * role = PySequence_Fast_GET_ITEM(pair, 0);
        PyObject * content = PySequence_Fast_GET_ITEM(pair, 1);
        const char * role_utf8 = PyUnicode_AsUTF8(role);
        const char * content_utf8 = PyUnicode_AsUTF8(content);
        if (role_utf8 == NULL || content_utf8 == NULL) {
            Py_DECREF(pair);
            Py_DECREF(seq);
            return NULL;
        }
        roles.push_back(role_utf8);
        contents.push_back(content_utf8);
        Py_DECREF(pair);
    }
    Py_DECREF(seq);

    std::vector<yai_msg> msgs;
    msgs.reserve(roles.size());
    for (size_t i = 0; i < roles.size(); i++) {
        yai_msg m;
        m.role = roles[i].c_str();
        m.content = contents[i].c_str();
        msgs.push_back(m);
    }

    CallbackCtx ctx;
    ctx.callback = (on_token == Py_None) ? NULL : on_token;
    ctx.stopped = 0;

    yai_stats stats;
    memset(&stats, 0, sizeof(stats));
    char err[512];
    err[0] = '\0';
    int rc = 0;

    /* The whole generation runs without the GIL; the callback takes it back. */
    Py_BEGIN_ALLOW_THREADS
    rc = yai_generate_chat_ex(self->session,
                              msgs.empty() ? NULL : msgs.data(), (int32_t) msgs.size(),
                              max_tokens, temperature, (uint32_t) seed,
                              grammar, think,
                              token_cb, &ctx, &stats, err, sizeof(err));
    Py_END_ALLOW_THREADS

    if (rc == 2) {
        PyErr_Format(bridge_error, "%s", err[0] ? err : "the model failed while generating");
        return NULL;
    }
    if (!ctx.error.empty()) {
        PyErr_Format(bridge_error, "%s", ctx.error.c_str());
        return NULL;
    }

    PyObject * out = Py_BuildValue(
        "{s:i,s:i,s:d,s:d,s:d,s:i,s:i}",
        "n_prompt", (int) stats.n_prompt,
        "n_gen", (int) stats.n_gen,
        "prompt_ms", stats.prompt_ms,
        "gen_ms", stats.gen_ms,
        "tokens_per_second", stats.tokens_per_second,
        "cancelled", (int) stats.cancelled,
        "context_full", (int) stats.context_full);
    return out;
}

static PyMethodDef Session_methods[] = {
    {"generate", (PyCFunction) Session_generate, METH_VARARGS | METH_KEYWORDS,
     "generate(messages, max_tokens=256, temperature=0.3, seed=0, on_token=None, "
     "grammar=None, think=True) -> stats"},
    {"describe", (PyCFunction) Session_describe, METH_NOARGS, "describe() -> str"},
    {"cancel", (PyCFunction) Session_cancel, METH_NOARGS, "cancel() -> None"},
    {NULL, NULL, 0, NULL},
};

static PyTypeObject SessionType = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "youssef_llama.Session",
    .tp_basicsize = sizeof(Session),
    .tp_dealloc = (destructor) Session_dealloc,
    .tp_flags = Py_TPFLAGS_DEFAULT,
    .tp_doc = "One loaded GGUF model, generating inside this process.",
    .tp_methods = Session_methods,
    .tp_init = (initproc) Session_init,
    .tp_new = Session_new,
};

/* ------------------------------------------------------------------ module */
static PyObject * mod_version(PyObject *, PyObject *) {
    return PyUnicode_FromString(yai_version());
}

static PyMethodDef module_methods[] = {
    {"version", mod_version, METH_NOARGS, "version() -> the llama.cpp build string"},
    {NULL, NULL, 0, NULL},
};

static struct PyModuleDef moduledef = {
    PyModuleDef_HEAD_INIT,
    .m_name = "youssef_llama",
    .m_doc = "On-device inference (llama.cpp) inside the phone backend's process.",
    .m_size = -1,
    .m_methods = module_methods,
};

PyMODINIT_FUNC PyInit_youssef_llama(void) {
    if (PyType_Ready(&SessionType) < 0) {
        return NULL;
    }
    PyObject * m = PyModule_Create(&moduledef);
    if (m == NULL) {
        return NULL;
    }
    bridge_error = PyErr_NewException("youssef_llama.BridgeError", NULL, NULL);
    if (bridge_error == NULL) {
        Py_DECREF(m);
        return NULL;
    }
    Py_INCREF(bridge_error);
    if (PyModule_AddObject(m, "BridgeError", bridge_error) < 0) {
        Py_DECREF(bridge_error);
        Py_DECREF(m);
        return NULL;
    }
    Py_INCREF(&SessionType);
    if (PyModule_AddObject(m, "Session", (PyObject *) &SessionType) < 0) {
        Py_DECREF(&SessionType);
        Py_DECREF(m);
        return NULL;
    }
    return m;
}
