# Copyright 2019 Ram Rachum and collaborators.
# This program is distributed under the MIT license.

import functools
import inspect
import opcode
import os
import sys
import re
import collections
import datetime as datetime_module
import itertools
import threading
import traceback

from .variables import CommonVariable, Exploding, BaseVariable
from . import utils, pycompat
if pycompat.PY2:
    from io import open


ipython_filename_pattern = re.compile('^<ipython-input-([0-9]+)-.*>$')
ansible_filename_pattern = re.compile(r'^(.+\.zip)[/|\\](ansible[/|\\]modules[/|\\].+\.py)$')
ipykernel_filename_pattern = re.compile(r'^/var/folders/.*/ipykernel_[0-9]+/[0-9]+.py$')
RETURN_OPCODES = {
    'RETURN_GENERATOR', 'RETURN_VALUE', 'RETURN_CONST',
    'INSTRUMENTED_RETURN_GENERATOR', 'INSTRUMENTED_RETURN_VALUE',
    'INSTRUMENTED_RETURN_CONST', 'YIELD_VALUE', 'INSTRUMENTED_YIELD_VALUE'
}


def get_local_reprs(frame, watch=(), custom_repr=(), max_length=None, normalize=False):
    code = frame.f_code
    vars_order = (code.co_varnames + code.co_cellvars + code.co_freevars +
                  tuple(frame.f_locals.keys()))

    result_items = [(key, utils.get_shortish_repr(value, custom_repr,
                                                  max_length, normalize))
                    for key, value in frame.f_locals.items()]
    result_items.sort(key=lambda key_value: vars_order.index(key_value[0]))
    result = collections.OrderedDict(result_items)

    for variable in watch:
        result.update(sorted(variable.items(frame, normalize)))
    return result


class UnavailableSource(object):
    def __getitem__(self, i):
        return u'SOURCE IS UNAVAILABLE'


source_and_path_cache = {}


def get_path_and_source_from_frame(frame):
    globs = frame.f_globals or {}
    module_name = globs.get('__name__')
    file_name = frame.f_code.co_filename
    cache_key = (module_name, file_name)
    try:
        return source_and_path_cache[cache_key]
    except KeyError:
        pass
    loader = globs.get('__loader__')

    source = None
    if hasattr(loader, 'get_source'):
        try:
            source = loader.get_source(module_name)
        except ImportError:
            pass
        if source is not None:
            source = source.splitlines()
    if source is None:
        ipython_filename_match = ipython_filename_pattern.match(file_name)
        ansible_filename_match = ansible_filename_pattern.match(file_name)
        ipykernel_filename_match = ipykernel_filename_pattern.match(file_name)
        if ipykernel_filename_match:
            try:
                import linecache
                _, _, source, _ = linecache.cache.get(file_name)
                source = [line.rstrip() for line in source] # remove '\n' at the end
            except Exception:
                pass
        elif ipython_filename_match:
            entry_number = int(ipython_filename_match.group(1))
            try:
                import IPython
                ipython_shell = IPython.get_ipython()
                ((_, _, source_chunk),) = ipython_shell.history_manager. \
                                  get_range(0, entry_number, entry_number + 1)
                source = source_chunk.splitlines()
            except Exception:
                pass
        elif ansible_filename_match:
            try:
                import zipfile
                archive_file = zipfile.ZipFile(ansible_filename_match.group(1), 'r')
                source = archive_file.read(ansible_filename_match.group(2).replace('\\', '/')).splitlines()
            except Exception:
                pass
        else:
            try:
                with open(file_name, 'rb') as fp:
                    source = fp.read().splitlines()
            except utils.file_reading_errors:
                pass
    if not source:
        # We used to check `if source is None` but I found a rare bug where it
        # was empty, but not `None`, so now we check `if not source`.
        source = UnavailableSource()

    # If we just read the source from a file, or if the loader did not
    # apply tokenize.detect_encoding to decode the source into a
    # string, then we should do that ourselves.
    if isinstance(source[0], bytes):
        encoding = 'utf-8'
        for line in source[:2]:
            # File coding may be specified. Match pattern from PEP-263
            # (https://www.python.org/dev/peps/pep-0263/)
            match = re.search(br'coding[:=]\s*([-\w.]+)', line)
            if match:
                encoding = match.group(1).decode('ascii')
                break
        source = [pycompat.text_type(sline, encoding, 'replace') for sline in
                  source]

    result = (file_name, source)
    source_and_path_cache[cache_key] = result
    return result


def get_write_function(output, overwrite):
    is_path = isinstance(output, (pycompat.PathLike, str))
    if overwrite and not is_path:
        raise Exception('`overwrite=True` can only be used when writing '
                        'content to file.')
    if output is None:
        def write(s):
            stderr = sys.stderr
            try:
                stderr.write(s)
            except UnicodeEncodeError:
                # God damn Python 2
                stderr.write(utils.shitcode(s))
    elif is_path:
        return FileWriter(output, overwrite).write
    elif callable(output):
        write = output
    else:
        assert isinstance(output, utils.WritableStream)

        def write(s):
            output.write(s)
    return write


class FileWriter(object):
    def __init__(self, path, overwrite):
        self.path = pycompat.text_type(path)
        self.overwrite = overwrite

    def write(self, s):
        with open(self.path, 'w' if self.overwrite else 'a',
                  encoding='utf-8') as output_file:
            output_file.write(s)
        self.overwrite = False


thread_global = threading.local()
DISABLED = bool(os.getenv('PYSNOOPER_DISABLED', ''))

class Tracer:
    """
    Snoop on the function, writing everything it's doing to stderr.

    This is useful for debugging.

    When you decorate a function with `@pysnooper.snoop()`
    or wrap a block of code in `with pysnooper.snoop():`, you'll get a log of
    every line that ran in the function and a play-by-play of every local
    variable that changed.

    If stderr is not easily accessible for you, you can redirect the output to
    a file::

        @pysnooper.snoop('/my/log/file.log')

    See values of some expressions that aren't local variables::

        @pysnooper.snoop(watch=('foo.bar', 'self.x["whatever"]'))

    Expand values to see all their attributes or items of lists/dictionaries:

        @pysnooper.snoop(watch_explode=('foo', 'self'))

    (see Advanced Usage in the README for more control)

    Show snoop lines for functions that your function calls::

        @pysnooper.snoop(depth=2)

    Start all snoop lines with a prefix, to grep for them easily::

        @pysnooper.snoop(prefix='ZZZ ')

    On multi-threaded apps identify which thread are snooped in output::

        @pysnooper.snoop(thread_info=True)

    Customize how values are represented as strings::

        @pysnooper.snoop(custom_repr=((type1, custom_repr_func1),
                         (condition2, custom_repr_func2), ...))

    Variables and exceptions get truncated to 100 characters by default. You
    can customize that:

        @pysnooper.snoop(max_variable_length=200)

    You can also use `max_variable_length=None` to never truncate them.

    Show timestamps relative to start time rather than wall time::

        @pysnooper.snoop(relative_time=True)

    The output is colored for easy viewing by default, except on Windows.
    Disable colors like so:

        @pysnooper.snoop(color=False)

    """

    def __init__(self, output=None, watch=(), watch_explode=(), depth=1,
        prefix='', overwrite=False, thread_info=False, custom_repr=(),
        max_variable_length=100, normalize=False, relative_time=False,
        color=True):
        """Initialize the tracer with provided options."""
        self.output = output
        self.watch = watch or ()
        self.watch_explode = watch_explode or ()
        self.depth = depth
        self.prefix = prefix or ''
        self.overwrite = overwrite
        self.thread_info = thread_info
        self.custom_repr = custom_repr or ()
        self.max_variable_length = max_variable_length
        self.normalize = normalize
        self.relative_time = relative_time
        self.color = color

        self._writer = get_write_function(self.output, self.overwrite)
        self.start_time = datetime_module.datetime.now()
        self._prev_trace = None
        self.started = False
        self._thread_info_padding = 0

    def __call__(self, function_or_class):
        """Wrap a function (or a class) with tracing."""
        if isinstance(function_or_class, type):
            return self._wrap_class(function_or_class)
        else:
            return self._wrap_function(function_or_class)

    def _wrap_class(self, cls):
        """Wrap methods of a class so that they are traced when called."""
        try:
            for attr_name in dir(cls):
                if attr_name.startswith('__') and attr_name.endswith('__'):
                    continue
                try:
                    attr = getattr(cls, attr_name)
                except Exception:
                    continue
                if callable(attr):
                    wrapped = self._wrap_function(attr)
                    setattr(cls, attr_name, wrapped)
        except Exception:
            # If anything goes wrong wrapping, fail gracefully by returning the class
            pass
        return cls

    def _wrap_function(self, function):
        """Wrap a function so that tracing is enabled during its execution."""
        tracer = self

        @functools.wraps(function)
        def wrapper(*args, **kwargs):
            if DISABLED:
                return function(*args, **kwargs)
            old_trace = sys.gettrace()
            # Enable tracing for this thread during the function execution
            sys.settrace(tracer.trace)
            try:
                return function(*args, **kwargs)
            finally:
                sys.settrace(old_trace)
        return wrapper

    def write(self, s):
        """Write string to the configured output."""
        self._writer(s)

    def __enter__(self):
        """Enter a context: start tracing in the current thread."""
        if DISABLED:
            return self
        self._prev_trace = sys.gettrace()
        thread_global.tracer = self
        sys.settrace(self.trace)
        self.started = True
        return self

    def __exit__(self, exc_type, exc_value, exc_traceback):
        """Exit a context: stop tracing in the current thread."""
        try:
            if getattr(thread_global, 'tracer', None) is self:
                sys.settrace(self._prev_trace)
        finally:
            thread_global.tracer = None
            self.started = False
        # Do not suppress exceptions
        return False

    def _is_internal_frame(self, frame):
        """Return True if the frame should be ignored by the tracer."""
        try:
            filename = frame.f_code.co_filename
        except Exception:
            return True
        if not filename:
            return True
        if filename.startswith('<') and filename.endswith('>'):
            return True
        # Skip common library paths to reduce noise
        internal_markers = ['site-packages', 'dist-packages', '/lib/python', '/usr/lib/python']
        for marker in internal_markers:
            if marker in filename:
                return True
        return False

    def set_thread_info_padding(self, thread_info):
        """Adjust padding for thread info if requested."""
        if not thread_info:
            self._thread_info_padding = 0
            return
        try:
            name_len = len(threading.current_thread().name)
            self._thread_info_padding = max(self._thread_info_padding, name_len)
        except Exception:
            self._thread_info_padding = 0

    def trace(self, frame, event, arg):
        """Trace function called on events. Logs line-by-line execution with locals."""
        if DISABLED:
            return None
        if self._is_internal_frame(frame):
            return self.trace
        if event != 'line' and event != 'call':
            return self.trace

        try:
            path_name, source_lines = get_path_and_source_from_frame(frame)
        except Exception:
            path_name, source_lines = ('<unknown>', [])
        filename = path_name
        lineno = getattr(frame.f_code, 'co_firstlineno', 0)
        try:
            lineno = frame.f_lineno
        except Exception:
            pass

        func_name = frame.f_code.co_name

        # Build locals representation
        try:
            locals_repr = get_local_reprs(frame, watch=self.watch,
                                          custom_repr=self.custom_repr,
                                          max_length=self.max_variable_length,
                                          normalize=self.normalize)
            local_parts = [f"{k}={v}" for k, v in locals_repr.items()]
            locals_str = ', '.join(local_parts)
        except Exception:
            locals_str = ''

        # Current line text if available
        line_text = ''
        try:
            if isinstance(source_lines, list) and (lineno - 1) < len(source_lines):
                line_text = source_lines[lineno - 1].strip()
        except Exception:
            line_text = ''

        # Thread info
        thread_prefix = ''
        if self.thread_info:
            tname = threading.current_thread().name
            thread_prefix = f'[{tname}] '

        # Relative time
        time_prefix = ''
        if self.relative_time:
            try:
                elapsed = (datetime_module.datetime.now() - self.start_time).total_seconds()
                time_prefix = f'+{elapsed:.6f}s '
            except Exception:
                time_prefix = ''

        prefix = self.prefix if self.prefix else ''
        thread_pad = ''
        if self._thread_info_padding:
            thread_pad = ' ' * max(0, self._thread_info_padding - len(thread_prefix))

        log_line = (f"{thread_prefix}{time_prefix}{prefix}{path_name}:{lineno} - "
                    f"{func_name}() | {locals_str} | {line_text}")

        self.write(log_line + "\n")

        return self.trace
