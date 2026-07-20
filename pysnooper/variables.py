import itertools
import abc
try:
    from collections.abc import Mapping, Sequence
except ImportError:
    from collections import Mapping, Sequence
from copy import deepcopy

from . import utils
from . import pycompat


def needs_parentheses(source):
    def code(s):
        return compile(s, '<variable>', 'eval').co_code

    return code('{}.x'.format(source)) != code('({}).x'.format(source))


class BaseVariable(pycompat.ABC):

    def __init__(self, source, exclude=()):
        """Initialize a variable representation.

        - source: a string expression or key used to resolve the main value from a frame.
        - exclude: iterable of keys to exclude when listing child items.
        """
        self.source = source
        self.exclude = tuple(exclude)
        # Determine if we need parentheses when accessing attributes on the source.
        if isinstance(self.source, str) and needs_parentheses(self.source):
            self.unambiguous_source = '({})'.format(self.source)
        else:
            self.unambiguous_source = self.source

        self._fingerprint = None  # lazy cache if needed

    def items(self, frame, normalize=False):
        """Return the list of items for this variable based on the given frame.

        The method attempts to resolve the main value using:
        - If frame is a Mapping and source is a key, use frame[source].
        - Otherwise, try evaluating `source` as an expression in the frame's globals/locals.
        - Fallback to None if resolution fails.
        """
        main_value = None

        # If frame is a mapping-like object, try direct lookup first
        if isinstance(frame, Mapping) and isinstance(self.source, str):
            try:
                if self.source in frame:
                    main_value = frame[self.source]
            except Exception:
                main_value = None

        # If not resolved yet, try evaluating the source expression against the frame
        if main_value is None:
            try:
                namespace_globals = getattr(frame, 'f_globals', {}) if not isinstance(frame, Mapping) else {}
                namespace_locals = getattr(frame, 'f_locals', {}) if not isinstance(frame, Mapping) else {}
                main_value = eval(self.source, namespace_globals, namespace_locals)
            except Exception:
                # Fallback: look up by name in locals/globals if possible
                if isinstance(self.source, str):
                    try:
                        if isinstance(frame, Mapping):
                            if self.source in frame:
                                main_value = frame[self.source]
                        else:
                            namespace_globals = getattr(frame, 'f_globals', {}) if hasattr(frame, '__dict__') is False else {}
                            namespace_locals = getattr(frame, 'f_locals', {}) if hasattr(frame, '__dict__') is False else {}
                            if self.source in namespace_locals:
                                main_value = namespace_locals[self.source]
                            elif self.source in namespace_globals:
                                main_value = namespace_globals[self.source]
                    except Exception:
                        main_value = None

        return self._items(main_value, normalize)

    @abc.abstractmethod
    def _items(self, key, normalize=False):
        """TODO: Implement this function"""
        pass

    @property
    def _fingerprint(self):
        """Return a fingerprint describing this variable for hashing/comparison."""
        return (self.__class__, self.source, tuple(self.exclude))

    def __hash__(self):
        """Hash based on the fingerprint."""
        return hash(self._fingerprint)

    def __eq__(self, other):
        """Equality based on class and fingerprint."""
        if not isinstance(other, BaseVariable):
            return False
        return self._fingerprint == other._fingerprint


class CommonVariable(BaseVariable):
    def _items(self, main_value, normalize=False):
        result = [(self.source, utils.get_shortish_repr(main_value, normalize=normalize))]
        for key in self._safe_keys(main_value):
            try:
                if key in self.exclude:
                    continue
                value = self._get_value(main_value, key)
            except Exception:
                continue
            result.append((
                '{}{}'.format(self.unambiguous_source, self._format_key(key)),
                utils.get_shortish_repr(value)
            ))
        return result

    def _safe_keys(self, main_value):
        try:
            for key in self._keys(main_value):
                yield key
        except Exception:
            pass

    def _keys(self, main_value):
        return ()

    def _format_key(self, key):
        raise NotImplementedError

    def _get_value(self, main_value, key):
        raise NotImplementedError


class Attrs(CommonVariable):
    def _keys(self, main_value):
        return itertools.chain(
            getattr(main_value, '__dict__', ()),
            getattr(main_value, '__slots__', ())
        )

    def _format_key(self, key):
        return '.' + key

    def _get_value(self, main_value, key):
        return getattr(main_value, key)


class Keys(CommonVariable):
    def _keys(self, main_value):
        return main_value.keys()

    def _format_key(self, key):
        return '[{}]'.format(utils.get_shortish_repr(key))

    def _get_value(self, main_value, key):
        return main_value[key]


class Indices(Keys):
    _slice = slice(None)

    def _keys(self, main_value):
        return range(len(main_value))[self._slice]

    def __getitem__(self, item):
        assert isinstance(item, slice)
        result = deepcopy(self)
        result._slice = item
        return result


class Exploding(BaseVariable):
    def _items(self, main_value, normalize=False):
        if isinstance(main_value, Mapping):
            cls = Keys
        elif isinstance(main_value, Sequence):
            cls = Indices
        else:
            cls = Attrs

        return cls(self.source, self.exclude)._items(main_value, normalize)
