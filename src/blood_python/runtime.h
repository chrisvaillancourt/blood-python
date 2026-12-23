/* The tables that each package's generated file fills in, and `runtime.c` reads. */

#include <float.h>
#include <limits.h>
#include <math.h>
#include <string.h>

typedef struct {
    const char *name;
    const char *const *words;
    Py_ssize_t count;
} bpy_choice;

typedef struct {
    PyStructSequence_Desc desc;
    PyTypeObject *type;
} bpy_record_kind;

typedef struct {
    const char *name; /* with the module, as in "pkg.ParseError" */
    const char *doc;
    const char *const *attributes;
    Py_ssize_t count;
    PyObject *type;
} bpy_error_kind;

typedef struct {
    const char *name; /* without the module */
    PyType_Spec *spec;
    void (*drop)(uint64_t);
    PyTypeObject *type;
} bpy_class_kind;
