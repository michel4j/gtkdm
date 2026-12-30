"""Pure-Python Display Loader core for GtkDM.

Provides GTK- and EPICS-agnostic file path resolution, Macro parsing and
interpolation, GTK 4 ``.ui`` XML rewriting (for top-level ``DisplayWindow``
and embedded ``DisplayFrame`` targets), relative ``pixbuf`` asset resolution,
and ADR-0003 deduplication keys.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import hashlib
import logging
import os
import re
import string
import xml.etree.ElementTree as ET

from . import migrations

logger = logging.getLogger('gtkdm')

_MACRO_PATTERN = re.compile(r'(\w+)=([^,]*)')
_FORMATTER = string.Formatter()

WINDOW_OBJECT_ID = 'related_display'
EMBEDDED_OBJECT_ID = 'embedded_display'


@dataclass(frozen=True)
class PreparedDisplay:
    """Prepared Display XML and metadata ready for ``Gtk.Builder``.

    :ivar full_path: Normalized absolute path to the ``.ui`` Display file.
    :ivar directory: Parent directory of :attr:`full_path`.
    :ivar filename: Basename of :attr:`full_path`.
    :ivar xml: Rewritten UTF-8 XML document string with XML declaration.
    :ivar macros: Merged Macro dictionary applied to the Display.
    :ivar macro_spec: Canonical sorted ``key=value,...`` Macro string.
    :ivar key: SHA-256 deduplication key derived from ``full_path`` and
        ``macro_spec``.
    :ivar object_id: Root object ID to retrieve from ``Gtk.Builder``.
    :ivar top_levels: Ordered object IDs to instantiate for embedded Displays
        (or ``(WINDOW_OBJECT_ID,)`` for top-level Displays).
    :ivar missing_macros: Deduplicated Macro keys referenced in XML properties
        but absent from :attr:`macros`.
    """

    full_path: str
    directory: str
    filename: str
    xml: str
    macros: dict[str, str]
    macro_spec: str
    key: str
    object_id: str
    top_levels: tuple[str, ...]
    missing_macros: tuple[str, ...]


def default_search_paths(
    cwd: str | os.PathLike[str] | None = None,
    *,
    env_var: str = 'GTKDM_DISPLAY_PATH',
) -> list[str]:
    """Build the default ordered search path list for Displays, assets, and Strip Charts.

    Combines ``cwd`` (or :func:`os.getcwd`) with non-empty entries from
    ``env_var`` split on :data:`os.pathsep`, preserving order and removing
    duplicates.

    :param cwd: Base working directory to search first; defaults to
        :func:`os.getcwd`.
    :param env_var: Environment variable containing additional search
        directories separated by :data:`os.pathsep`.
    :returns: Deduplicated list of directory paths.
    """
    base = os.fspath(cwd) if cwd is not None else os.getcwd()
    raw = [base, *(p for p in os.environ.get(env_var, '').split(os.pathsep) if p)]
    seen: set[str] = set()
    result: list[str] = []
    for entry in raw:
        if entry and entry not in seen:
            seen.add(entry)
            result.append(entry)
    return result


def resolve_path(
    path: str | os.PathLike[str] | None,
    *,
    search_paths: Sequence[str | os.PathLike[str]] | None = None,
    root_path: str | os.PathLike[str] | Sequence[str | os.PathLike[str]] | None = None,
) -> str | None:
    """Resolve a Display, asset, or Strip Chart file path to an absolute path.

    Absolute paths are returned normalized if they exist. Relative paths are
    searched in order across ``root_path`` (if provided) followed by
    ``search_paths`` (defaulting to :func:`default_search_paths`).

    :param path: Relative or absolute file path to resolve.
    :param search_paths: Ordered fallback directories to search. Defaults to
        :func:`default_search_paths` when ``None``.
    :param root_path: Optional parent directory or ordered sequence of
        directories searched before ``search_paths``.
    :returns: Normalized absolute path to the first existing match, or ``None``
        if not found.
    """
    if not path:
        return None

    path_str = os.fspath(path)
    if not path_str:
        return None

    if os.path.isabs(path_str):
        return os.path.abspath(path_str) if os.path.exists(path_str) else None

    extra_paths: list[str] = []
    if root_path:
        if isinstance(root_path, (str, os.PathLike)):
            extra_paths = [os.fspath(root_path)]
        else:
            extra_paths = [os.fspath(p) for p in root_path if p]

    fallback_paths = (
        [os.fspath(p) for p in search_paths if p]
        if search_paths is not None
        else default_search_paths()
    )

    seen: set[str] = set()
    for directory in (*extra_paths, *fallback_paths):
        if not directory or directory in seen:
            continue
        seen.add(directory)
        candidate = os.path.join(directory, path_str)
        if os.path.exists(candidate):
            return os.path.abspath(candidate)

    return None


def parse_macro_spec(macro_spec: str | None) -> dict[str, str]:
    """Parse a Macro specification string into a key-value dictionary.

    :param macro_spec: Macro string in ``"key=value,key=value,..."`` format.
    :returns: Mapping of Macro names to string values.
    """
    if not macro_spec:
        return {}
    return dict(_MACRO_PATTERN.findall(macro_spec))


def compress_macro(macros: Mapping[str, object]) -> str:
    """Serialize a Macro mapping into a canonical sorted specification string.

    :param macros: Mapping of Macro names to values.
    :returns: Macro specification in ``"key=value,key=value,..."`` format sorted
        by key.
    """
    return ','.join(f'{key}={value}' for key, value in sorted(macros.items()))


def merge_macros(
    base: Mapping[str, object] | None,
    override: str | Mapping[str, object] | None = None,
) -> tuple[dict[str, str], str]:
    """Merge base Macros with an optional override spec or mapping.

    :param base: Base Macro mapping (for example, top-level manager Macros).
    :param override: Optional override Macro string or mapping.
    :returns: Tuple of ``(merged_dict, canonical_macro_spec)``.
    """
    merged: dict[str, str] = {str(k): str(v) for k, v in (base or {}).items()}
    if isinstance(override, Mapping):
        merged.update({str(k): str(v) for k, v in override.items()})
    elif override:
        merged.update(parse_macro_spec(override))
    return merged, compress_macro(merged)


def format_with_macros(text: str, macros: Mapping[str, object]) -> tuple[str, list[str]]:
    """Substitute ``{macro}`` placeholders in ``text``, preserving missing keys.

    Unlike :meth:`str.format`, missing keys are left intact in the output and
    reported in the returned list rather than raising :exc:`KeyError`, so one
    missing Macro does not abort substitution of remaining placeholders.

    :param text: Input text containing optional ``{macro}`` placeholders.
    :param macros: Mapping of Macro names to replacement values.
    :returns: Tuple of ``(formatted_text, missing_keys)`` where
        ``missing_keys`` preserves first-seen order without duplicates.
    """
    if '{' not in text and '}' not in text:
        return text, []

    try:
        tokens = list(_FORMATTER.parse(text))
    except ValueError:
        return text, []

    out: list[str] = []
    missing: list[str] = []
    seen_missing: set[str] = set()

    for literal_text, field_name, format_spec, conversion in tokens:
        out.append(literal_text)
        if field_name is None:
            continue
        try:
            obj, _used_key = _FORMATTER.get_field(field_name, (), macros)
        except (KeyError, IndexError, AttributeError):
            conv = f'!{conversion}' if conversion else ''
            spec = f':{format_spec}' if format_spec else ''
            out.append(f'{{{field_name}{conv}{spec}}}')
            root_key = field_name.split('.', 1)[0].split('[', 1)[0]
            if root_key not in seen_missing:
                seen_missing.add(root_key)
                missing.append(root_key)
            continue

        converted = _FORMATTER.convert_field(obj, conversion)
        out.append(_FORMATTER.format_field(converted, format_spec or ''))

    return ''.join(out), missing


def update_properties(
    tree: ET.ElementTree | ET.Element,
    macros: Mapping[str, object],
) -> list[str]:
    """Interpolate ``{macro}`` placeholders across all XML ``<property>`` elements.

    Each property is formatted independently using :func:`format_with_macros`
    so missing keys are preserved and reported without aborting remaining
    properties.

    :param tree: Parsed ``.ui`` ElementTree or root Element.
    :param macros: Mapping of Macro names to values.
    :returns: Ordered, deduplicated list of missing Macro keys encountered.
    """
    missing_all: list[str] = []
    seen: set[str] = set()
    for prop in tree.findall('.//object/property'):
        if not prop.text:
            continue
        formatted, missing = format_with_macros(prop.text, macros)
        prop.text = formatted
        for key in missing:
            if key not in seen:
                seen.add(key)
                missing_all.append(key)
    return missing_all


def resolve_asset_properties(
    tree: ET.ElementTree | ET.Element,
    *,
    root_path: str | os.PathLike[str] | Sequence[str | os.PathLike[str]] | None = None,
    search_paths: Sequence[str | os.PathLike[str]] | None = None,
) -> None:
    """Resolve relative ``pixbuf`` XML properties to absolute filesystem paths.

    Because ``Gtk.Builder.new_from_string`` has no base directory, resolving
    relative ``pixbuf`` asset paths in XML removes the need for process-global
    ``os.chdir()`` calls during Display instantiation.

    :param tree: Parsed ``.ui`` ElementTree or root Element.
    :param root_path: Enclosing Display directory or ordered directories to
        search first.
    :param search_paths: Fallback search directories (defaults to
        :func:`default_search_paths`).
    """
    for prop in tree.findall('.//object/property[@name="pixbuf"]'):
        if not prop.text:
            continue
        raw = prop.text.strip()
        if not raw or os.path.isabs(raw):
            continue
        resolved = resolve_path(raw, search_paths=search_paths, root_path=root_path)
        if resolved:
            prop.text = resolved


def display_key(
    full_path: str | os.PathLike[str],
    macros: str | Mapping[str, object] = '',
) -> str:
    """Compute the ADR-0003 deduplication key for a Display path and Macros.

    Hashes the normalized absolute path and canonical sorted Macro
    specification using SHA-256.

    :param full_path: Path to the Display ``.ui`` file.
    :param macros: Macro specification string or mapping.
    :returns: Hexadecimal SHA-256 digest identifying the ``(path, macros)``
        instance.
    """
    norm_path = os.path.abspath(os.fspath(full_path))
    if isinstance(macros, Mapping):
        macro_spec = compress_macro(macros)
    else:
        macro_spec = compress_macro(parse_macro_spec(macros))
    payload = f'{norm_path}\0{macro_spec}'.encode('utf-8')
    return hashlib.sha256(payload).hexdigest()


def _serialize_tree(tree: ET.ElementTree) -> str:
    """Serialize an ElementTree to a UTF-8 XML string with XML declaration."""
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(
        tree.getroot(),
        encoding='unicode',
        method='xml',
    )


def prepare_window_display(
    full_path: str | os.PathLike[str],
    *,
    base_macros: Mapping[str, object] | None = None,
    macros_spec: str | Mapping[str, object] = '',
    search_paths: Sequence[str | os.PathLike[str]] | None = None,
) -> PreparedDisplay:
    """Prepare a ``.ui`` Display file for top-level ``DisplayWindow`` loading.

    Rewrites the top-level ``GtkWindow`` to ``DisplayWindow`` with ID
    :data:`WINDOW_OBJECT_ID`, merges and interpolates Macros, resolves relative
    ``pixbuf`` asset paths, and computes the deduplication key.

    :param full_path: Path to the ``.ui`` Display file.
    :param base_macros: Base Macros inherited from the active DisplayManager.
    :param macros_spec: Additional Macro string or mapping overriding
        ``base_macros``.
    :param search_paths: Fallback directories for resolving relative ``pixbuf``
        assets.
    :returns: :class:`PreparedDisplay` ready for ``Gtk.Builder``.
    :raises ValueError: If the ``.ui`` document contains no ``GtkWindow`` object.
    """
    norm_path = os.path.abspath(os.fspath(full_path))
    directory, filename = os.path.split(norm_path)

    tree = ET.parse(norm_path)
    if migrations.get_schema_version(tree.getroot()) < migrations.CURRENT_SCHEMA_VERSION:
        migrations.migrate_tree(tree)
    window = tree.find(".//object[@class='GtkWindow']")
    if window is None:
        raise ValueError(f"Display '{norm_path}' has no GtkWindow object")

    window.set('class', 'DisplayWindow')
    window.set('id', WINDOW_OBJECT_ID)
    for child_el in list(window.findall('./child')):
        if child_el.get('type') is None and child_el.find('./object') is not None:
            child_el.tag = 'property'
            child_el.set('name', 'display-content')
            break

    merged, macro_spec = merge_macros(base_macros, macros_spec)
    missing = update_properties(tree, merged)
    if missing:
        logger.warning(
            'Macro(s) %s not specified for display "%s"',
            ', '.join(missing),
            filename,
        )

    resolve_asset_properties(tree, root_path=directory, search_paths=search_paths)

    return PreparedDisplay(
        full_path=norm_path,
        directory=directory,
        filename=filename,
        xml=_serialize_tree(tree),
        macros=merged,
        macro_spec=macro_spec,
        key=display_key(norm_path, merged),
        object_id=WINDOW_OBJECT_ID,
        top_levels=(WINDOW_OBJECT_ID,),
        missing_macros=tuple(missing),
    )


def prepare_embedded_display(
    full_path: str | os.PathLike[str],
    *,
    base_macros: Mapping[str, object] | None = None,
    macros_spec: str | Mapping[str, object] = '',
    search_paths: Sequence[str | os.PathLike[str]] | None = None,
) -> PreparedDisplay:
    """Prepare a ``.ui`` Display file for embedding inside a ``DisplayFrame``.

    Extracts the root child widget inside ``GtkWindow``, assigns it
    :data:`EMBEDDED_OBJECT_ID`, collects non-``GtkWindow`` top-level object
    IDs, merges and interpolates Macros, resolves relative ``pixbuf`` asset
    paths, and computes the deduplication key.

    :param full_path: Path to the ``.ui`` Display file.
    :param base_macros: Base Macros inherited from the active DisplayManager.
    :param macros_spec: Additional Macro string or mapping overriding
        ``base_macros``.
    :param search_paths: Fallback directories for resolving relative ``pixbuf``
        assets.
    :returns: :class:`PreparedDisplay` ready for
        ``Gtk.Builder.add_objects_from_string``.
    :raises ValueError: If the ``.ui`` document has no embeddable child inside
        ``GtkWindow``.
    """
    norm_path = os.path.abspath(os.fspath(full_path))
    directory, filename = os.path.split(norm_path)

    tree = ET.parse(norm_path)
    if migrations.get_schema_version(tree.getroot()) < migrations.CURRENT_SCHEMA_VERSION:
        migrations.migrate_tree(tree)
    child = tree.find(".//object[@class='GtkWindow']/child/object[1]")
    if child is None:
        raise ValueError(f"Display '{norm_path}' has no embeddable GtkWindow child object")

    child.set('id', EMBEDDED_OBJECT_ID)

    window_ids = {
        el.get('id')
        for el in tree.findall("./object[@class='GtkWindow']")
        if el.get('id')
    }
    non_window_ids = [
        el_id
        for el in tree.findall('./object')
        if (el_id := el.get('id')) and el_id not in window_ids
    ]
    top_levels = tuple(dict.fromkeys([*non_window_ids, EMBEDDED_OBJECT_ID]))

    merged, macro_spec = merge_macros(base_macros, macros_spec)
    missing = update_properties(tree, merged)
    if missing:
        logger.warning(
            'Macro(s) %s not specified for display "%s"',
            ', '.join(missing),
            filename,
        )

    resolve_asset_properties(tree, root_path=directory, search_paths=search_paths)

    return PreparedDisplay(
        full_path=norm_path,
        directory=directory,
        filename=filename,
        xml=_serialize_tree(tree),
        macros=merged,
        macro_spec=macro_spec,
        key=display_key(norm_path, merged),
        object_id=EMBEDDED_OBJECT_ID,
        top_levels=top_levels,
        missing_macros=tuple(missing),
    )
