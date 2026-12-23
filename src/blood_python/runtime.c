/* The C half of the bridge. The file that `glue.py` writes defines the tables from `runtime.h`,
   includes this one, then adds a wrapper per function. It's all one translation unit. */

#define BPY_LOCAL __attribute__((visibility("hidden")))

static PyObject *bpy_base_error, *bpy_trap_error;

/* An instance of a Blood class. Blood lends a value to one call at a time, so calls on the same
   object take turns. */
typedef struct {
    PyObject_HEAD
    uint64_t handle;
    PyThread_type_lock lock;
} bpy_instance;

/* ---- Threads ---- */

/* Blood keeps memory for each thread that calls it. Its own cleanup at thread exit misses some of
   that, so each Python thread's state holds a capsule that cleans up when the thread ends. */
static _Thread_local int bpy_watched;

static void bpy_thread_ends(PyObject *capsule) {
    /* At exit, or after a fork, another thread may be the one that clears this state. */
    if (PyCapsule_GetPointer(capsule, NULL) == (void *)&bpy_watched) {
        blood_thread_leave();
        bpy_watched = 0;
    }
}

static void bpy_watch(void) {
    if (bpy_watched) return;
    PyObject *error = PyErr_GetRaisedException();
    PyObject *state = PyThreadState_GetDict(); /* borrowed */
    PyObject *capsule = PyCapsule_New(&bpy_watched, NULL, bpy_thread_ends);
    if (state && capsule && !PyDict_SetItem(state, bpy_trap_error, capsule)) bpy_watched = 1;
    Py_XDECREF(capsule);
    PyErr_SetRaisedException(error); /* and drop any from above: this can wait for another call */
}

/* ---- One call ---- */

typedef struct {
    PyThreadState *saved; /* set while this thread runs without the GIL */
    PyThread_type_lock held;
    PyObject **stack;
    Py_ssize_t count, room;
    int failed; /* a Python exception is set */
    /* What to raise after the object is unlocked. Creating an exception can run the program's own
       code, and that may use the object. */
    const bpy_error_kind *raising; /* its message and attributes are on the stack */
    const char *problem;           /* a format for the name of `class` */
    const bpy_class_kind *class;
} bpy_call;

static void bpy_start(bpy_call *c, PyObject *self) {
    memset(c, 0, sizeof *c);
    PyThread_type_lock lock = self ? ((bpy_instance *)self)->lock : NULL;
    bpy_watch();
    c->saved = PyEval_SaveThread();
    if (lock) {
        PyThread_acquire_lock(lock, WAIT_LOCK);
        c->held = lock;
    }
}

static void bpy_attach(bpy_call *c) {
    if (c->saved) {
        PyEval_RestoreThread(c->saved);
        c->saved = NULL;
    }
}

static void bpy_push(bpy_call *c, PyObject *o) {
    if (c->failed || !o) {
        Py_XDECREF(o);
        c->failed = 1;
        return;
    }
    if (c->count == c->room) {
        Py_ssize_t room = c->room ? c->room * 2 : 16;
        PyObject **stack = PyMem_Realloc(c->stack, (size_t)room * sizeof *stack);
        if (!stack) {
            Py_DECREF(o);
            PyErr_NoMemory();
            c->failed = 1;
            return;
        }
        c->stack = stack;
        c->room = room;
    }
    c->stack[c->count++] = o;
}

/* Points `items` at the last `n` objects, which the caller now owns. */
static int bpy_pop(bpy_call *c, Py_ssize_t n, PyObject ***items) {
    if (c->failed) return -1;
    if (n < 0 || n > c->count) {
        PyErr_SetString(PyExc_SystemError, "blood-python: unbalanced result");
        c->failed = 1;
        return -1;
    }
    c->count -= n;
    *items = n ? c->stack + c->count : NULL;
    return 0;
}

static void bpy_clear(bpy_call *c) {
    while (c->count) Py_DECREF(c->stack[--c->count]);
    PyMem_Free(c->stack);
    c->stack = NULL;
    c->room = 0;
}

static void bpy_raise(bpy_call *c) {
    if (c->problem) {
        PyErr_Format(bpy_base_error, c->problem, c->class->name);
        return;
    }
    const bpy_error_kind *e = c->raising;
    PyObject **items;
    if (bpy_pop(c, 1 + e->count, &items)) return;
    PyObject *made = PyObject_CallFunctionObjArgs(e->type, items[0], NULL);
    for (Py_ssize_t i = 0; i < e->count; i++) {
        if (made && PyObject_SetAttrString(made, e->attributes[i], items[1 + i])) Py_CLEAR(made);
    }
    for (Py_ssize_t i = 0; i <= e->count; i++) Py_DECREF(items[i]);
    if (made) {
        PyErr_SetObject(e->type, made);
        Py_DECREF(made);
    }
}

static PyObject *bpy_finish(bpy_call *c) {
    /* Read the trap before anything else can run Blood code on this thread. */
    char why[1024] = "unknown trap";
    int32_t trap = blood_last_trap_code();
    if (trap && blood_last_trap_msg()) {
        strncpy(why, blood_last_trap_msg(), sizeof why - 1);
        why[sizeof why - 1] = 0;
    }
    if (c->held) PyThread_release_lock(c->held);
    bpy_attach(c);
    PyObject *out = NULL;
    if (trap) {
        PyErr_Clear();
        PyErr_Format(bpy_trap_error, "%s", strncmp(why, "trap: ", 6) ? why : why + 6);
    } else if (!c->failed) {
        if (c->raising || c->problem) {
            bpy_raise(c);
        } else if (c->count == 1) {
            out = c->stack[--c->count];
        } else {
            PyErr_SetString(PyExc_SystemError, "blood-python: no single result");
        }
    }
    bpy_clear(c);
    return out;
}

/* ---- What the Blood shims call to build the result ---- */

#define CALL ((bpy_call *)(uintptr_t)cx)

BPY_LOCAL void bpy_open(uint64_t cx) { bpy_attach(CALL); }
BPY_LOCAL void bpy_none(uint64_t cx) { bpy_push(CALL, Py_NewRef(Py_None)); }
BPY_LOCAL void bpy_boolean(uint64_t cx, bool v) { bpy_push(CALL, PyBool_FromLong(v)); }
BPY_LOCAL void bpy_int(uint64_t cx, int64_t v) { bpy_push(CALL, PyLong_FromLongLong(v)); }
BPY_LOCAL void bpy_uint(uint64_t cx, uint64_t v) { bpy_push(CALL, PyLong_FromUnsignedLongLong(v)); }
BPY_LOCAL void bpy_float(uint64_t cx, double v) { bpy_push(CALL, PyFloat_FromDouble(v)); }

BPY_LOCAL void bpy_text(uint64_t cx, const uint8_t *p, size_t n) {
    bpy_push(CALL, PyUnicode_FromStringAndSize(n ? (const char *)p : "", (Py_ssize_t)n));
}

BPY_LOCAL void bpy_bytes(uint64_t cx, const uint8_t *p, size_t n) {
    bpy_push(CALL, PyBytes_FromStringAndSize(n ? (const char *)p : "", (Py_ssize_t)n));
}

#define BPY_BULK(NAME, T, MAKE)                                                                    \
    BPY_LOCAL void NAME(uint64_t cx, const T *p, size_t n) {                                       \
        if (CALL->failed) return;                                                                  \
        PyObject *out = PyList_New((Py_ssize_t)n);                                                 \
        for (size_t i = 0; out && i < n; i++) {                                                    \
            PyObject *item = MAKE(p[i]);                                                           \
            if (!item || PyList_SetItem(out, (Py_ssize_t)i, item)) Py_CLEAR(out);                  \
        }                                                                                          \
        bpy_push(CALL, out);                                                                       \
    }
BPY_BULK(bpy_ints, int64_t, PyLong_FromLongLong)
BPY_BULK(bpy_uints, uint64_t, PyLong_FromUnsignedLongLong)
BPY_BULK(bpy_floats, double, PyFloat_FromDouble)

/* Moves the last `N` objects into a new container. The setters take over each reference. */
#define BPY_GATHER(CX, N, MAKE, SET)                                                               \
    do {                                                                                           \
        Py_ssize_t n = (Py_ssize_t)(N);                                                            \
        PyObject **items;                                                                          \
        if (bpy_pop(CX, n, &items)) return;                                                        \
        PyObject *out = MAKE;                                                                      \
        for (Py_ssize_t i = 0; i < n; i++) {                                                       \
            if (out) {                                                                             \
                SET(out, i, items[i]);                                                             \
            } else {                                                                               \
                Py_DECREF(items[i]);                                                               \
            }                                                                                      \
        }                                                                                          \
        bpy_push(CX, out);                                                                         \
    } while (0)

BPY_LOCAL void bpy_list(uint64_t cx, uint64_t count) {
    BPY_GATHER(CALL, count, PyList_New(n), PyList_SetItem);
}

BPY_LOCAL void bpy_tuple(uint64_t cx, uint64_t count) {
    BPY_GATHER(CALL, count, PyTuple_New(n), PyTuple_SetItem);
}

BPY_LOCAL void bpy_record(uint64_t cx, uint64_t kind) {
    bpy_record_kind *r = &bpy_records[kind];
    BPY_GATHER(CALL, r->desc.n_in_sequence, PyStructSequence_New(r->type),
               PyStructSequence_SetItem);
}

BPY_LOCAL void bpy_word(uint64_t cx, uint64_t choice, uint64_t at) {
    bpy_push(CALL, PyUnicode_InternFromString(bpy_choices[choice].words[at]));
}

BPY_LOCAL void bpy_object(uint64_t cx, uint64_t class, uint64_t handle) {
    bpy_class_kind *k = &bpy_classes[class];
    bpy_instance *o = CALL->failed ? NULL : PyObject_New(bpy_instance, k->type);
    if (!o) {
        k->drop(handle);
        CALL->failed = 1;
        return;
    }
    o->handle = handle;
    o->lock = PyThread_allocate_lock();
    if (!o->lock) {
        Py_DECREF(o);
        PyErr_NoMemory();
        CALL->failed = 1;
        return;
    }
    bpy_push(CALL, (PyObject *)o);
}

BPY_LOCAL void bpy_fail(uint64_t cx, uint64_t error) { CALL->raising = &bpy_errors[error]; }

BPY_LOCAL void bpy_unusable(uint64_t cx, uint64_t class) {
    CALL->class = &bpy_classes[class];
    CALL->problem = "this %s is unusable since an earlier call on it trapped";
}

BPY_LOCAL void bpy_too_many(uint64_t cx, uint64_t class) {
    CALL->class = &bpy_classes[class];
    CALL->problem = "no room for another %s: a package can hold about 65,000 objects at a time, and can "
                    "make about 69 billion before the process has to restart";
}

static void bpy_dealloc(PyObject *self) {
    PyTypeObject *type = Py_TYPE(self);
    bpy_instance *o = (bpy_instance *)self;
    bpy_watch();
    for (bpy_class_kind *k = bpy_classes; k->name; k++) {
        if (k->type == type) k->drop(o->handle);
    }
    if (o->lock) PyThread_free_lock(o->lock);
    ((freefunc)PyType_GetSlot(type, Py_tp_free))(self);
    Py_DECREF(type);
}

/* ---- Arguments ---- */

typedef struct {
    const char *function;
    const char *const *names;
    Py_ssize_t count, required;
} bpy_signature;

/* Sorts arguments into `out` by parameter. One that wasn't passed stays NULL. */
static int bpy_sort(const bpy_signature *s, PyObject *const *args, Py_ssize_t given,
                    PyObject *names, PyObject **out) {
    if (given > s->count) {
        PyErr_Format(PyExc_TypeError, "%s() takes at most %zd arguments (%zd given)", s->function,
                     s->count, given);
        return -1;
    }
    for (Py_ssize_t i = 0; i < given; i++) out[i] = args[i];
    Py_ssize_t named = names ? PyTuple_Size(names) : 0;
    for (Py_ssize_t k = 0; k < named; k++) {
        PyObject *name = PyTuple_GetItem(names, k);
        Py_ssize_t i = 0;
        while (i < s->count && PyUnicode_CompareWithASCIIString(name, s->names[i])) i++;
        if (i == s->count) {
            PyErr_Format(PyExc_TypeError, "%s() got an unexpected keyword argument '%U'",
                         s->function, name);
            return -1;
        }
        if (out[i]) {
            PyErr_Format(PyExc_TypeError, "%s() got multiple values for argument '%s'",
                         s->function, s->names[i]);
            return -1;
        }
        out[i] = args[given + k];
    }
    for (Py_ssize_t i = 0; i < s->required; i++) {
        if (!out[i]) {
            PyErr_Format(PyExc_TypeError, "%s() missing required argument '%s'", s->function,
                         s->names[i]);
            return -1;
        }
    }
    return 0;
}

/* The same for a constructor, which gets a tuple and a dict. `out` borrows from them. */
static inline int bpy_sort_new(const bpy_signature *s, PyObject *args, PyObject *kwargs,
                               PyObject **out) {
    Py_ssize_t given = PyTuple_Size(args), named = kwargs ? PyDict_Size(kwargs) : 0;
    PyObject **flat = PyMem_Malloc((size_t)(given + named + 1) * sizeof *flat);
    PyObject *names = flat ? PyTuple_New(named) : NULL, *key, *value;
    int bad = -1;
    if (!flat) PyErr_NoMemory();
    if (names) {
        for (Py_ssize_t i = 0; i < given; i++) flat[i] = PyTuple_GetItem(args, i);
        for (Py_ssize_t at = 0, i = 0; i < named && PyDict_Next(kwargs, &at, &key, &value); i++) {
            PyTuple_SetItem(names, i, Py_NewRef(key));
            flat[given + i] = value;
        }
        bad = bpy_sort(s, flat, given, names, out);
        Py_DECREF(names);
    }
    PyMem_Free(flat);
    return bad;
}

static int bpy_wrong(const bpy_signature *s, Py_ssize_t i, const char *want, PyObject *got) {
    PyObject *type = PyType_GetName(Py_TYPE(got));
    if (type) {
        PyErr_Format(PyExc_TypeError, "%s() argument '%s' must be %s, not %U", s->function,
                     s->names[i], want, type);
        Py_DECREF(type);
    }
    return -1;
}

static int bpy_range(const bpy_signature *s, Py_ssize_t i, const char *kind) {
    if (PyErr_Occurred() && !PyErr_ExceptionMatches(PyExc_OverflowError)) return -1;
    PyErr_Format(PyExc_OverflowError, "%s() argument '%s' doesn't fit in %s", s->function,
                 s->names[i], kind);
    return -1;
}

static int bpy_as_int(const bpy_signature *s, Py_ssize_t i, PyObject *o, const char *kind,
                      int64_t low, int64_t high, int64_t *out) {
    PyObject *n = PyIndex_Check(o) ? PyNumber_Index(o) : NULL;
    if (!n) return PyErr_Occurred() ? -1 : bpy_wrong(s, i, "int", o);
    long long v = PyLong_AsLongLong(n);
    Py_DECREF(n);
    if ((v == -1 && PyErr_Occurred()) || v < low || v > high) return bpy_range(s, i, kind);
    *out = v;
    return 0;
}

static int bpy_as_uint(const bpy_signature *s, Py_ssize_t i, PyObject *o, const char *kind,
                       uint64_t high, uint64_t *out) {
    PyObject *n = PyIndex_Check(o) ? PyNumber_Index(o) : NULL;
    if (!n) return PyErr_Occurred() ? -1 : bpy_wrong(s, i, "int", o);
    unsigned long long v = PyLong_AsUnsignedLongLong(n);
    Py_DECREF(n);
    if ((v == ULLONG_MAX && PyErr_Occurred()) || v > high) return bpy_range(s, i, kind);
    *out = v;
    return 0;
}

static int bpy_as_float(const bpy_signature *s, Py_ssize_t i, PyObject *o, double *out) {
    double v = PyFloat_AsDouble(o);
    if (v == -1.0 && PyErr_Occurred()) {
        if (!PyErr_ExceptionMatches(PyExc_TypeError)) return -1;
        PyErr_Clear();
        return bpy_wrong(s, i, "float", o);
    }
    *out = v;
    return 0;
}

static inline int bpy_as_bool(const bpy_signature *s, Py_ssize_t i, PyObject *o, bool *out) {
    if (!PyBool_Check(o)) return bpy_wrong(s, i, "bool", o);
    *out = o == Py_True;
    return 0;
}

static inline int bpy_as_choice(const bpy_signature *s, Py_ssize_t i, PyObject *o,
                                const bpy_choice *c, uint64_t *out) {
    if (!PyUnicode_Check(o)) return bpy_wrong(s, i, "str", o);
    for (Py_ssize_t k = 0; k < c->count; k++) {
        if (!PyUnicode_CompareWithASCIIString(o, c->words[k])) {
            *out = (uint64_t)k;
            return 0;
        }
    }
    PyObject *all = PyUnicode_FromString("");
    for (Py_ssize_t k = 0; all && k < c->count; k++) {
        PyObject *next = PyUnicode_FromFormat("%U%s'%s'", all, k ? ", " : "", c->words[k]);
        Py_DECREF(all);
        all = next;
    }
    if (all) {
        PyErr_Format(PyExc_ValueError, "%s() argument '%s' must be one of %U, not %R", s->function,
                     s->names[i], all, o);
        Py_DECREF(all);
    }
    return -1;
}

/* An argument that Blood reads as a slice, and what to release afterwards. */
typedef struct {
    const void *data;
    size_t count;
    const uint64_t *ends;
    size_t texts;
    Py_buffer view;
    int viewed;
    void *copy, *copied_ends;
} bpy_slice;

static inline void bpy_release(bpy_slice *a) {
    if (a->viewed) PyBuffer_Release(&a->view);
    PyMem_Free(a->copy);
    PyMem_Free(a->copied_ends);
}

static inline int bpy_as_text(const bpy_signature *s, Py_ssize_t i, PyObject *o, bpy_slice *out) {
    if (!PyUnicode_Check(o)) return bpy_wrong(s, i, "str", o);
    Py_ssize_t n;
    out->data = PyUnicode_AsUTF8AndSize(o, &n);
    if (!out->data) return -1;
    out->count = (size_t)n;
    return 0;
}

static inline int bpy_as_bytes(const bpy_signature *s, Py_ssize_t i, PyObject *o, bpy_slice *out) {
    if (!PyObject_CheckBuffer(o)) return bpy_wrong(s, i, "a bytes-like object", o);
    if (PyObject_GetBuffer(o, &out->view, PyBUF_SIMPLE)) {
        if (!PyErr_ExceptionMatches(PyExc_BufferError)) return -1;
        PyErr_Clear();
        PyErr_Format(PyExc_TypeError, "%s() argument '%s' must be a bytes-like object, in one piece",
                     s->function, s->names[i]);
        return -1;
    }
    out->viewed = 1;
    out->data = out->view.buf;
    out->count = (size_t)out->view.len;
    return 0;
}

/* Whether Blood can read this buffer as it is. `codes` are the struct-module letters for the
   element type. The size of some varies by platform, so the item size decides between them. */
static int bpy_fits(const Py_buffer *view, const char *codes, Py_ssize_t size) {
    const char *format = view->format ? view->format : "B";
    if (*format == '@' || *format == '=' || *format == '<') format++;
    return *format && !format[1] && strchr(codes, *format) && view->itemsize == size &&
           view->ndim == 1 && PyBuffer_IsContiguous(view, 'C') &&
           (!view->len || (uintptr_t)view->buf % (size_t)size == 0);
}

static inline int bpy_as_writable(const bpy_signature *s, Py_ssize_t i, PyObject *o,
                                  const char *want, const char *codes, Py_ssize_t size,
                                  bpy_slice *out) {
    if (!PyObject_CheckBuffer(o)) return bpy_wrong(s, i, want, o);
    if (PyObject_GetBuffer(o, &out->view, PyBUF_FULL)) {
        if (!PyErr_ExceptionMatches(PyExc_BufferError)) return -1;
        PyErr_Clear();
        return bpy_wrong(s, i, want, o);
    }
    out->viewed = 1;
    if (!bpy_fits(&out->view, codes, size)) {
        PyErr_Format(PyExc_TypeError,
                     "%s() argument '%s' must be %s, not one of '%s' with %d dimension(s)",
                     s->function, s->names[i], want, out->view.format ? out->view.format : "B",
                     out->view.ndim);
        return -1;
    }
    out->data = out->view.buf;
    out->count = (size_t)(out->view.len / size);
    return 0;
}

/* Borrows a buffer of these numbers, or copies any other sequence. `convert` checks and stores
   one number. */
typedef int (*bpy_convert)(const bpy_signature *, Py_ssize_t, PyObject *, void *);

static inline int bpy_as_numbers(const bpy_signature *s, Py_ssize_t i, PyObject *o,
                                 const char *want, const char *codes, Py_ssize_t size,
                                 bpy_convert convert, bpy_slice *out) {
    /* Bytes are a sequence of numbers too, but packed values are the likelier meaning. */
    if (PyUnicode_Check(o) || PyBytes_Check(o) || PyByteArray_Check(o)) {
        return bpy_wrong(s, i, want, o);
    }
    if (PyObject_CheckBuffer(o)) {
        if (!PyObject_GetBuffer(o, &out->view, PyBUF_FULL_RO)) {
            if (bpy_fits(&out->view, codes, size)) {
                out->viewed = 1;
                out->data = out->view.buf;
                out->count = (size_t)(out->view.len / size);
                return 0;
            }
            int dimensions = out->view.ndim;
            PyBuffer_Release(&out->view);
            if (dimensions != 1) {
                PyErr_Format(PyExc_TypeError, "%s() argument '%s' must have one dimension, not %d",
                             s->function, s->names[i], dimensions);
                return -1;
            }
        } else if (PyErr_ExceptionMatches(PyExc_BufferError)) {
            PyErr_Clear();
        } else {
            return -1;
        }
    }
    if (!PySequence_Check(o)) return bpy_wrong(s, i, want, o);
    Py_ssize_t n = PySequence_Size(o);
    if (n < 0) return -1;
    if (n > PY_SSIZE_T_MAX / size || !(out->copy = PyMem_Malloc((size_t)(n ? n * size : 1)))) {
        PyErr_NoMemory();
        return -1;
    }
    for (Py_ssize_t k = 0; k < n; k++) {
        PyObject *item = PySequence_GetItem(o, k);
        if (!item) return -1;
        int bad = convert(s, i, item, (char *)out->copy + k * size);
        Py_DECREF(item);
        if (bad) return -1;
    }
    out->data = out->copy;
    out->count = (size_t)n;
    return 0;
}

#define BPY_INT(NAME, KIND, LOW, HIGH)                                                             \
    static inline int bpy_store_##NAME(const bpy_signature *s, Py_ssize_t i, PyObject *o,          \
                                       void *to) {                                                 \
        int64_t v;                                                                                 \
        if (bpy_as_int(s, i, o, KIND, LOW, HIGH, &v)) return -1;                                   \
        *(NAME##_t *)to = (NAME##_t)v;                                                             \
        return 0;                                                                                  \
    }
#define BPY_UINT(NAME, KIND, HIGH)                                                                 \
    static inline int bpy_store_##NAME(const bpy_signature *s, Py_ssize_t i, PyObject *o,          \
                                       void *to) {                                                 \
        uint64_t v;                                                                                \
        if (bpy_as_uint(s, i, o, KIND, HIGH, &v)) return -1;                                       \
        *(NAME##_t *)to = (NAME##_t)v;                                                             \
        return 0;                                                                                  \
    }
BPY_INT(int8, "8 bits", INT8_MIN, INT8_MAX)
BPY_INT(int16, "16 bits", INT16_MIN, INT16_MAX)
BPY_INT(int32, "32 bits", INT32_MIN, INT32_MAX)
BPY_INT(int64, "64 bits", INT64_MIN, INT64_MAX)
BPY_UINT(uint8, "8 bits without a sign", UINT8_MAX)
BPY_UINT(uint16, "16 bits without a sign", UINT16_MAX)
BPY_UINT(uint32, "32 bits without a sign", UINT32_MAX)
BPY_UINT(uint64, "64 bits without a sign", UINT64_MAX)

static inline int bpy_store_double(const bpy_signature *s, Py_ssize_t i, PyObject *o, void *to) {
    return bpy_as_float(s, i, o, to);
}

static inline int bpy_store_float(const bpy_signature *s, Py_ssize_t i, PyObject *o, void *to) {
    double v;
    if (bpy_as_float(s, i, o, &v)) return -1;
    if (isfinite(v) && fabs(v) > FLT_MAX) return bpy_range(s, i, "32 bits");
    *(float *)to = (float)v;
    return 0;
}

/* Blood may assume that nothing else reads or writes a slice that it can change. */
static inline int bpy_apart(const bpy_signature *s, Py_ssize_t i, const bpy_slice *a, Py_ssize_t k,
                            const bpy_slice *b) {
    if (!a->viewed || !b->viewed || !a->view.len || !b->view.len) return 0;
    uintptr_t at = (uintptr_t)a->view.buf, other = (uintptr_t)b->view.buf;
    if (at >= other + (uintptr_t)b->view.len || other >= at + (uintptr_t)a->view.len) return 0;
    PyErr_Format(PyExc_ValueError, "%s() arguments '%s' and '%s' share memory", s->function,
                 s->names[i], s->names[k]);
    return -1;
}

/* Joins a sequence of strings end to end, and notes where each one stops. */
static inline int bpy_as_texts(const bpy_signature *s, Py_ssize_t i, PyObject *o, bpy_slice *out) {
    if (!PySequence_Check(o) || PyUnicode_Check(o)) {
        return bpy_wrong(s, i, "a sequence of str", o);
    }
    Py_ssize_t n = PySequence_Size(o);
    if (n < 0) return -1;
    if (n > PY_SSIZE_T_MAX / 8 || !(out->copied_ends = PyMem_Malloc((size_t)(n ? n * 8 : 1)))) {
        PyErr_NoMemory();
        return -1;
    }
    size_t used = 0, room = 0;
    for (Py_ssize_t k = 0; k < n; k++) {
        PyObject *item = PySequence_GetItem(o, k);
        if (!item) return -1;
        Py_ssize_t length = 0;
        const char *text = NULL;
        if (!PyUnicode_Check(item)) {
            bpy_wrong(s, i, "a sequence of str", item);
        } else {
            text = PyUnicode_AsUTF8AndSize(item, &length);
        }
        if (text && used + (size_t)length > room) {
            room = (used + (size_t)length) * 2;
            void *grown = PyMem_Realloc(out->copy, room);
            if (grown) {
                out->copy = grown;
            } else {
                PyErr_NoMemory();
                text = NULL;
            }
        }
        if (text && length) memcpy((char *)out->copy + used, text, (size_t)length);
        Py_DECREF(item);
        if (!text) return -1;
        used += (size_t)length;
        ((uint64_t *)out->copied_ends)[k] = used;
    }
    out->data = out->copy;
    out->count = used;
    out->ends = out->copied_ends;
    out->texts = (size_t)n;
    return 0;
}

/* ---- Module ---- */

static int bpy_add(PyObject *module, const char *name, PyObject *o) {
    return o ? PyModule_AddObjectRef(module, name, o) : -1;
}

static const char *bpy_leaf(const char *name) {
    const char *dot = strrchr(name, '.');
    return dot ? dot + 1 : name;
}

static int bpy_fill(PyObject *module, const char *base, const char *trap) {
    if (!bpy_base_error) {
        bpy_base_error = PyErr_NewExceptionWithDoc(
            base, "Any error raised by this package's Blood code.", NULL, NULL);
    }
    if (bpy_add(module, "BloodError", bpy_base_error)) return -1;
    if (!bpy_trap_error) {
        bpy_trap_error = PyErr_NewExceptionWithDoc(
            trap, "A check failed while Blood code ran, such as an index out of range.",
            bpy_base_error, NULL);
    }
    if (bpy_add(module, "TrapError", bpy_trap_error)) return -1;
    for (bpy_error_kind *e = bpy_errors; e->name; e++) {
        if (!e->type) e->type = PyErr_NewExceptionWithDoc(e->name, e->doc, bpy_base_error, NULL);
        if (bpy_add(module, bpy_leaf(e->name), e->type)) return -1;
    }
    for (bpy_record_kind *r = bpy_records; r->desc.name; r++) {
        if (!r->type) r->type = PyStructSequence_NewType(&r->desc);
        if (bpy_add(module, bpy_leaf(r->desc.name), (PyObject *)r->type)) return -1;
    }
    for (bpy_class_kind *k = bpy_classes; k->name; k++) {
        if (!k->type) k->type = (PyTypeObject *)PyType_FromSpec(k->spec);
        if (bpy_add(module, k->name, (PyObject *)k->type)) return -1;
    }
    return 0;
}
