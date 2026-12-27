from __future__ import annotations

import functools
import subprocess
import uuid
from pathlib import Path
from typing import Optional

import gi

from gtkdm.editor.widgets.mimic import MimicType
from gtkdm.editor.widgets.window import Root

gi.require_version('Gtk', '4.0')

from gi.repository import Gtk, GObject

import xml.etree.ElementTree as ElementTree
from gtkdm.editor.utils import log, generate_subclasses


@functools.cache
def get_enum_to_str(enum):
    return {
        value: en.value_nick for value, en in enum.__enum_values__.items()
    }


_TOP_LEVELS = {}


class Item(GObject.Object):
    id: str = GObject.Property(type=str, default='')
    object_class: str = GObject.Property(type=str, default='')
    template: bool = GObject.Property(type=bool, default=False)
    property: bool = GObject.Property(type=bool, default=False)
    requires: dict = GObject.Property(type=object)
    parent: "Item" = GObject.Property(type=object)
    parent_class: str = GObject.Property(type=str, default='')
    child_name: str = GObject.Property(type=str, default='')
    uuid: str = GObject.Property(type=str)
    selected: bool = GObject.Property(type=bool, default=False)
    properties: dict = GObject.Property(type=object)
    layout: dict = GObject.Property(type=object)
    signals: list = GObject.Property(type=object)
    styles: list = GObject.Property(type=object)
    children: list = GObject.Property(type=object)

    def __init__(
            self,
            *args,
            requires=None,
            properties=None,
            layout=None,
            signals=None,
            styles=None,
            children=None,
            **kwargs
    ):
        properties = properties or {}
        layout = layout or {}
        requires = requires or {}
        signals = signals or []
        styles = styles or []
        children = children or []

        super().__init__(
            properties=properties, layout=layout, requires=requires, signals=signals, styles=styles,
            children=children, **kwargs
        )

    @classmethod
    def new_from_xml_element(
            cls,
            root: ElementTree.Element,
            parent: Optional["Item"] = None,
            registry: Optional[dict] = None
    ):
        """
        Construct an Item from GTK Builder XML object element

        :param root: a <child>...</child> element or a <interface>...</interface> element
        :param parent: parent Item to which this object belongs
        :param registry: A dictionary to store id <-> Item mappings
        """
        item = Item()

        element = root.find('./object')
        if element is None:
            element = root.find('./template')
            if element:
                item.set_properties(template=True, parent_class=element.get("parent"))

        if not element:
            log.error('Invalid UI file')
            item.set_properties(object_class='GtkWindow')
            return None

        if root.tag == 'property':
            item.set_properties(property=True, child_name=root.get('name'))
        else:
            item.set_properties(child_name=root.get('type'), property=False)

        obj_id = element.get('id') or ''
        unique_id = f'__{uuid.uuid4().hex}'

        if registry is not None:
            registry[unique_id] = item

        item.set_properties(
            id=obj_id,
            object_class=element.get('class'),
            parent=parent,
            uuid=unique_id,
            requires={prop.get('lib'): prop.get('version') for prop in root.findall('./requires')},
            properties={
                prop.get('name'): prop.text for prop in element.findall('./property')
                if not prop.find('./object')
            },
            layout={prop.get('name'): prop.text for prop in element.findall('./layout/property')},
            styles=[cls.get('name') for cls in element.findall('./style/class')],
            signals=[signal.attrib for signal in element.findall('./signal')]
        )

        # Special property children first:
        item.set_properties(
            children=[
                Item.new_from_xml_element(prop, parent=item, registry=registry)
                for prop in element.findall('./property')
                if prop.find('./object')
            ] + [
                Item.new_from_xml_element(child, parent=item, registry=registry)
                for child in element.findall('./child')
            ]
        )
        return item

    def to_xml(self, root: Optional[ElementTree.Element] = None, output: bool = False) -> ElementTree.ElementTree | None:
        tag = "object"
        attrs = {"class": self.object_class, 'id': self.id if output else self.uuid}

        # has_valid_id = bool(self.id) and not self.template
        # has_valid_id = has_valid_id and not (output and self.id.startswith("__"))
        # if has_valid_id:
        #     attrs.update(id=self.id)

        document_node = False
        if root is None:
            document_node = True
            root = ElementTree.Element("interface")
            for lib, version in self.requires.items():
                ElementTree.SubElement(root, 'requires', lib=lib, version=version)

            if self.template:
                tag = "template"
                attrs.update({"parent": self.parent_class})

        # remove empty attrs
        attrs = {key: value for key, value in attrs.items() if value not in ['', None]}
        doc = ElementTree.SubElement(root, tag, **attrs)

        # main properties
        for key, value in self.properties.items():
            ElementTree.SubElement(doc, "property", name=key).text = value

        # styles
        if self.styles:
            style_element = ElementTree.SubElement(doc, "style")
            for cls in self.styles:
                ElementTree.SubElement(style_element, "class", name=cls)

        # add layout properties
        if self.layout:
            layout_element = ElementTree.SubElement(doc, "layout")
            for key, value in self.layout.items():
                ElementTree.SubElement(layout_element, "property", name=key).text = value

        # add children
        for child in self.children:
            if child.property:
                tag = 'property'
                child_attrs = {"name": child.child_name}
            else:
                tag = 'child'
                child_attrs = {} if not child.child_name else {"type": child.child_name}
            child_element = ElementTree.SubElement(doc, tag, **child_attrs)
            child.to_xml(child_element, output=output)

        # signals:
        for signal in self.signals:
            ElementTree.SubElement(doc, "signal", **signal)

        if document_node:
            tree = ElementTree.ElementTree(root)
            ElementTree.indent(tree)
            return tree
        return None

    def __str__(self):
        return ElementTree.tostring(self.to_xml().getroot(), encoding='unicode', method='xml', xml_declaration=True)

    @staticmethod
    def new_from_string(data: str, registry: dict = None) -> 'Item':
        """
        Load a display from an xml string and use it to create an Item tree

        :param data: display data
        :param registry: id -> Item mapping
        :return: Item instance
        """
        root = ElementTree.fromstring(data)
        return Item.new_from_xml_element(root, registry=registry)

    @staticmethod
    def new_from_xml(file_path: Path, registry: dict = None) -> 'Item':
        """
        Load a display from an XML file and use it to create an Item tree

        :param file_path: absolute or relative path to display file
        :param registry: id -> Item mapping
        :return: Item instance
        """
        file_path = Path(file_path)
        if not file_path.exists():
            log.error(f'Display File {file_path} not found')
            return Item.new_from_xml_element(ElementTree.Element('empty'), registry=registry)

        log.info(f"Loading: {file_path}...")

        tree = ElementTree.parse(file_path)
        root = tree.getroot()
        return Item.new_from_xml_element(root, registry=registry)

    @staticmethod
    def new_from_blueprint(file_path: Path, registry: Optional[dict] = None) -> 'Item':
        """
        Load a display from a Blueprint file and use it to create an Item tree
        :param file_path: absolute or relative path to display file
        :param registry: id -> Item mapping
        :return: Item instance
        """
        file_path = Path(file_path)
        if not file_path.exists():
            log.error(f'Blueprint File {file_path} not found')
            return Item.new_from_xml_element(ElementTree.Element('empty'), registry=registry)

        log.info(f"Loading: {file_path}...")

        data = subprocess.check_output(['blueprint-compiler', 'compile', str(file_path)]).decode('utf-8')
        return Item.new_from_string(data)

    @staticmethod
    def new_from_widget(widget: Gtk.Widget, parent: Optional["Item"] = None) -> 'Item':
        """
        Create an Item instance from a Gtk.Widget instance
        :param widget: Gtk.Widget instance
        :param parent: parent Item instance
        :return: Item instance
        """

        unique_id = uuid.uuid4().hex
        item = Item()
        item.requires = {'gtk': '4.0', 'Adw': '1.0'}
        item.object_class = widget.__gtype__.name
        item.parent = parent
        item.uuid = unique_id
        builder_id = widget.get_buildable_id()
        item.id = None if builder_id and builder_id.startswith('___') else builder_id
        item.properties = {}
        for spec in widget.list_properties():
            not_editable = (
                    (not (spec.flags & GObject.ParamFlags.WRITABLE)) or
                    (spec.flags & GObject.ParamFlags.CONSTRUCT_ONLY) or
                    (spec.flags & GObject.ParamFlags.DEPRECATED) or
                    (not (spec.flags & GObject.ParamFlags.READABLE))
            )
            if not_editable:
                continue
            value = widget.get_property(spec.name)
            value_type = spec.default_value.__class__
            if value != spec.default_value:
                if isinstance(value, Gtk.Widget):
                    value = Item.new_from_widget(value, parent=item)
                    continue
                if hasattr(value_type, '__enum_values__'):
                    value = get_enum_to_str(value_type)[value]
                else:
                    value = str(value)
                item.properties[spec.name] = value

        item.styles = widget.get_css_classes()
        if 'design-selected' in item.styles:
            item.styles.remove('design-selected')
        item.properties.pop('css-classes', None)
        item.properties.pop('layout-manager', None)

        item.children = [
            Item.new_from_widget(child, parent=item)
            for child in widget.observe_children()
        ]
        return item


class SwappedTopLevel:
    def __init__(self, document: Document):
        self.document = document

    def __enter__(self):
        self.document.save_top_level()

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.document.restore_top_level()


class Document:
    path: Path | None
    registry: dict
    top_level: dict
    root_class: str
    template: bool
    model: Item

    def __init__(self, file_path: Path = None):
        self.builder = None
        self.path = file_path
        self.root = None
        self.registry = {}
        self.top_level = {}
        if file_path:
            self.load_from_file(file_path)

        self._top_level_names = [
            obj.__gtype__.name for obj in generate_subclasses(Gtk.Window)
        ]

    def get_root(self):
        return self.root

    def set_property(self, widget_name: str, prop_name: str, value):
        item = self.registry.get(widget_name)
        if item:
            item.properties[prop_name] = value

    def set_layout(self, widget_name: str, prop_name: str, value):
        item = self.registry.get(widget_name)
        if item:
            item.layout[prop_name] = value

    def get_widget(self, name: str) -> Gtk.Widget:
        return self.builder.get_object(name)

    def get_item(self, name: str) -> Item:
        return self.registry.get(name)

    def get_model(self) -> Item:
        return self.model

    def save_top_level(self):
        """
        Save the top level object class name
        """

        self.top_level = {
            'object_class': self.model.object_class,
            'template': self.model.template,
            'properties': self.model.properties,
            'children': self.model.children
        }
        new_top_level = f'Mimic{self.model.object_class}'
        if new_top_level not in _TOP_LEVELS:
            _TOP_LEVELS[new_top_level] = MimicType.create(new_top_level, self.model.object_class, Root)

        self.model.object_class = new_top_level
        self.model.template = False
        self.model.children = [child for child in self.top_level['children'] if child.child_name is None]
        self.model.properties = {
            'type_name': self.top_level['object_class'],
        }

    def restore_top_level(self):
        """
        Restore the top level object class name
        """
        if self.top_level:
            self.model.object_class = self.top_level['object_class']
            self.model.template = self.top_level['template']
            self.model.properties = self.top_level['properties']

    def make_builder(self):
        """
        Get Gtk.Builder instance from loaded display data
        :return: Gtk.Builder instance
        """
        log.debug('Creating builder from display data')
        with SwappedTopLevel(self):
            data = ElementTree.tostring(self.model.to_xml().getroot(), encoding='unicode', method='xml')

        self.builder = Gtk.Builder.new()
        success = self.builder.add_from_string(data)
        if not success:
            log.error('Failed to create builder from display data')
            return

        self.root = self.builder.get_object(self.model.uuid)
        for prop_name, raw_val in self.model.properties.items():
            pspec = self.root.find_property(prop_name)
            if pspec is None or not (pspec.flags & GObject.ParamFlags.WRITABLE):
                continue
            vtype = pspec.value_type
            try:
                if vtype == GObject.TYPE_BOOLEAN:
                    val = str(raw_val).strip().lower() in {'true', '1', 'yes'}
                elif vtype in (GObject.TYPE_INT, GObject.TYPE_UINT, GObject.TYPE_INT64, GObject.TYPE_UINT64):
                    val = int(raw_val)
                elif vtype in (GObject.TYPE_FLOAT, GObject.TYPE_DOUBLE):
                    val = float(raw_val)
                elif vtype == GObject.TYPE_STRING:
                    val = str(raw_val)
                else:
                    continue
                self.root.set_property(prop_name, val)
            except (TypeError, ValueError):
                continue

    def load_from_file(self, path: Path | str):
        """
        Load a display from a file and use it to create a DisplayModel instance

        :param path: absolute or relative path to display file
        :return: DisplayModel instance
        """
        self.path = Path(path).resolve()
        self.model = Item.new_from_xml(path, self.registry)
        self.root_class = self.model.object_class
        self.template = self.model.template
        self.make_builder()

    def save_to_file(self, path: Path):
        """
        Save the display model to a file

        :param path: absolute or relative path to save file
        """
        self.path = path
        tree = self.model.to_xml(output=True)
        tree.write(path, encoding='utf-8', xml_declaration=True, method='xml', short_empty_elements=True)
