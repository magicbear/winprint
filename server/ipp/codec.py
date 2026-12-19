"""RFC 8010 IPP binary encoding. Decoding leaves the stream at the document."""
import struct
from dataclasses import dataclass

OPERATION, JOB, END, PRINTER, UNSUPPORTED = 1, 2, 3, 4, 5
INTEGER, BOOLEAN, ENUM = 0x21, 0x22, 0x23
RESOLUTION, RANGE, COLLECTION = 0x32, 0x33, 0x34
TEXT, NAME, KEYWORD, URI, CHARSET, LANGUAGE, MIME = 0x41, 0x42, 0x44, 0x45, 0x47, 0x48, 0x49
MEMBER, END_COLLECTION = 0x4A, 0x37
HEADER_LIMIT = 256 * 1024


class DecodeError(ValueError):
    pass


@dataclass(frozen=True)
class Value:
    tag: int
    data: object


@dataclass
class Message:
    version: tuple[int, int]
    code: int
    request_id: int
    groups: list

    def encode(self):
        result = bytearray(struct.pack(">BBHI", *self.version, self.code, self.request_id))
        for group, attributes in self.groups:
            result.append(group)
            for name, values in attributes.items():
                for index, value in enumerate(values):
                    result.extend(_encode_value(name.encode() if index == 0 else b"", value))
        result.append(END)
        return bytes(result)


def values(tag, *items):
    return [Value(tag, item) for item in items]


def _wire(tag, name, data):
    return bytes([tag]) + struct.pack(">H", len(name)) + name + struct.pack(">H", len(data)) + data


def _encode_value(name, value):
    tag, data = value.tag, value.data
    if tag == COLLECTION:
        result = bytearray(_wire(tag, name, b""))
        for member, items in data.items():
            result.extend(_wire(MEMBER, b"", member.encode()))
            for item in items:
                result.extend(_encode_value(b"", item))
        result.extend(_wire(END_COLLECTION, b"", b""))
        return result
    if tag in (INTEGER, ENUM):
        data = struct.pack(">i", data)
    elif tag == BOOLEAN:
        data = bytes([int(data)])
    elif tag == RANGE:
        data = struct.pack(">ii", *data)
    elif tag == RESOLUTION:
        data = struct.pack(">iiB", *data)
    elif isinstance(data, str):
        data = data.encode("utf-8")
    return _wire(tag, name, data)


def decode(stream, max_header=HEADER_LIMIT):
    def read(count):
        if stream.tell() + count > max_header:
            raise DecodeError("IPP 属性过大")
        data = stream.read(count)
        if len(data) != count:
            raise DecodeError("IPP 数据截断")
        return data

    def field():
        return read(struct.unpack(">H", read(2))[0])

    def string(data):
        try:
            return data.decode("utf-8")
        except UnicodeError as exc:
            raise DecodeError("IPP 字符串编码无效") from exc

    def get_value(tag, data, depth):
        formats = {INTEGER: ">i", ENUM: ">i", RANGE: ">ii", RESOLUTION: ">iiB"}
        if tag in formats:
            try:
                unpacked = struct.unpack(formats[tag], data)
            except struct.error as exc:
                raise DecodeError("IPP 属性长度无效") from exc
            return unpacked[0] if len(unpacked) == 1 else unpacked
        if tag == BOOLEAN:
            if data not in (b"\0", b"\1"):
                raise DecodeError("IPP 布尔值无效")
            return data == b"\1"
        if tag == COLLECTION:
            if depth >= 8 or data:
                raise DecodeError("IPP collection 无效")
            return collection(depth + 1)
        if tag in (TEXT, NAME, KEYWORD, URI, CHARSET, LANGUAGE, MIME, 0x46):
            return string(data)
        if tag in (0x35, 0x36):  # text/nameWithLanguage
            if len(data) < 4:
                raise DecodeError("IPP 本地化字符串无效")
            lang_length = int.from_bytes(data[:2], "big")
            offset = 2 + lang_length
            if offset + 2 > len(data) or offset + 2 + int.from_bytes(data[offset:offset + 2], "big") != len(data):
                raise DecodeError("IPP 本地化字符串无效")
            return string(data[offset + 2:])
        return data

    def collection(depth):
        members = {}
        current = None
        while True:
            tag = read(1)[0]
            name, data = field(), field()
            if name or tag < 0x10:
                raise DecodeError("IPP collection 成员无效")
            if tag == END_COLLECTION:
                if data or any(not v for v in members.values()):
                    raise DecodeError("IPP collection 结束标记无效")
                return members
            if tag == MEMBER:
                current = string(data)
                if not current or current in members:
                    raise DecodeError("IPP collection 成员名称无效")
                members[current] = []
            elif current is not None:
                members[current].append(Value({0x35: TEXT, 0x36: NAME}.get(tag, tag), get_value(tag, data, depth)))
            else:
                raise DecodeError("IPP collection 缺少成员名称")

    major, minor, code, request_id = struct.unpack(">BBHI", read(8))
    groups = []
    current = None
    while True:
        tag = read(1)[0]
        if tag == END:
            return Message((major, minor), code, request_id, groups)
        if tag < 0x10:
            groups.append((tag, {}))
            current = None
            continue
        if not groups or tag in (MEMBER, END_COLLECTION):
            raise DecodeError("IPP 属性组无效")
        name, data = field(), field()
        attributes = groups[-1][1]
        if name:
            current = string(name)
            if current in attributes:
                raise DecodeError("IPP 属性重复")
            attributes[current] = []
        if current is None:
            raise DecodeError("IPP 续值缺少属性名称")
        attributes[current].append(Value({0x35: TEXT, 0x36: NAME}.get(tag, tag), get_value(tag, data, 0)))
