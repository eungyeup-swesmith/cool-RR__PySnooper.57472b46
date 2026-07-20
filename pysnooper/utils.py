# Copyright 2019 Ram Rachum and collaborators.
# This program is distributed under the MIT license.

import abc
import re

import sys
from .pycompat import ABC, string_types, collections_abc

def _check_methods(C, *methods):
    mro = C.__mro__
    for method in methods:
        for B in mro:
            if method in B.__dict__:
                if B.__dict__[method] is None:
                    return NotImplemented
                break
        else:
            return NotImplemented
    return True


class WritableStream(ABC):
    @abc.abstractmethod
    def write(self, s):
        pass

    @classmethod
    def __subclasshook__(cls, C):
        if cls is WritableStream:
            return _check_methods(C, 'write')
        return NotImplemented



file_reading_errors = (
    IOError,
    OSError,
    ValueError # IronPython weirdness.
)



def shitcode(s):
    return ''.join(
        (c if (0 < ord(c) < 256) else '?') for c in s
    )


def get_repr_function(item, custom_repr):
    """TODO: Implement this function"""
    # If a callable is provided, use it directly.
    if callable(custom_repr):
        return custom_repr

    # If a mapping (dict-like) is provided: map types to functions
    if isinstance(custom_repr, collections_abc.Mapping):
        mapping = custom_repr

        def _repr(obj):
            for typ, func in mapping.items():
                try:
                    if isinstance(obj, typ):
                        if callable(func):
                            return func(obj)
                        else:
                            return str(func)
                except TypeError:
                    # typ is not a type or tuple of types; skip
                    pass
            return repr(obj)

        return _repr

    # If a sequence of (type, function) pairs is provided
    if isinstance(custom_repr, (list, tuple)):
        pairs = []
        valid = True
        for pair in custom_repr:
            if isinstance(pair, tuple) and len(pair) == 2:
                t, f = pair
                pairs.append((t, f))
            else:
                valid = False
                break
        if valid:
            def _repr(obj):
                for typ, func in pairs:
                    try:
                        if isinstance(obj, typ):
                            if callable(func):
                                return func(obj)
                            else:
                                return str(func)
                    except TypeError:
                        continue
                return repr(obj)
            return _repr

    # Fallback: default Python repr
    return lambda o: repr(o)


DEFAULT_REPR_RE = re.compile(r' at 0x[a-f0-9A-F]{4,}')


def normalize_repr(item_repr):
    """Remove memory address (0x...) from a default python repr"""
    return DEFAULT_REPR_RE.sub('', item_repr)


def get_shortish_repr(item, custom_repr=(), max_length=None, normalize=False):
    repr_function = get_repr_function(item, custom_repr)
    try:
        r = repr_function(item)
    except Exception:
        r = 'REPR FAILED'
    r = r.replace('\r', '').replace('\n', '')
    if normalize:
        r = normalize_repr(r)
    if max_length:
        r = truncate(r, max_length)
    return r


def truncate(string, max_length):
    if (max_length is None) or (len(string) <= max_length):
        return string
    else:
        left = (max_length - 3) // 2
        right = max_length - 3 - left
        return u'{}...{}'.format(string[:left], string[-right:])


def ensure_tuple(x):
    if isinstance(x, collections_abc.Iterable) and \
                                               not isinstance(x, string_types):
        return tuple(x)
    else:
        return (x,)



