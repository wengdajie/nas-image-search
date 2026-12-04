"""Read the primary TIFF canvas without pulling Photoshop layers into memory."""
from contextlib import contextmanager
from struct import unpack
from tempfile import TemporaryFile

SIZES = {1:1, 2:1, 3:2, 4:4, 5:8, 6:1, 7:1, 8:2, 9:4, 10:8, 11:4, 12:8, 13:4,
         16:8, 17:8, 18:8}


class Directory:
    def __init__(self, stream):
        self.stream = stream
        stream.seek(0)
        self.header = stream.read(16)
        endian = {b'II': 'little', b'MM': 'big'}.get(self.header[:2])
        if endian is None:
            raise ValueError('无效的 TIFF 文件头')
        self.endian = endian
        version = self.number(self.header[2:4])
        if version not in (42, 43):
            raise ValueError('不支持的 TIFF 版本')
        self.wide = version == 43
        self.word = 8 if self.wide else 4
        self.count_size = 8 if self.wide else 2
        self.offset = self.number(self.header[8:16] if self.wide else self.header[4:8])
        stream.seek(self.offset)
        count = self.number(stream.read(self.count_size))
        if not 1 <= count <= 65535:
            raise ValueError('无效的 TIFF 目录')
        self.entries = {}
        for _ in range(count):
            entry = stream.read(4 + self.word * 2)
            if len(entry) != 4 + self.word * 2:
                raise ValueError('不完整的 TIFF 目录')
            self.entries[self.number(entry[:2])] = entry

    def number(self, data):
        return int.from_bytes(data, self.endian)

    def size(self, entry):
        return SIZES.get(self.number(entry[2:4]), 0) * self.number(entry[4:-self.word])

    def values(self, tag):
        entry = self.entries[tag]
        fmt = {3:'H', 4:'I', 16:'Q'}[self.number(entry[2:4])]
        count = self.number(entry[4:-self.word])
        if not 1 <= count <= 262144:
            raise ValueError('无效的 TIFF 像素数据索引')
        size = self.size(entry)
        field = entry[-self.word:]
        if size > self.word:
            self.stream.seek(self.number(field))
            field = self.stream.read(size)
        return unpack(('<' if self.endian == 'little' else '>') + str(count) + fmt, field[:size])

    def dimensions(self):
        width, = self.values(256)
        height, = self.values(257)
        orientation = self.values(274)[0] if 274 in self.entries else 1
        return (height, width) if orientation in (5, 6, 7, 8) else (width, height)


@contextmanager
def primary_canvas(stream, check_canvas):
    directory = Directory(stream)
    check_canvas(*directory.dimensions(), 12)
    # Ordinary TIFFs pass straight through. Photoshop ImageSourceData, embedded
    # resources and XMP can otherwise dwarf the displayed canvas by gigabytes.
    extras = (37724, 34377, 700)
    if all(directory.size(directory.entries[t]) <= 1024**2 for t in extras if t in directory.entries):
        stream.seek(0)
        yield stream
        return
    offsets, lengths = (324, 325) if 324 in directory.entries else (273, 279)
    starts, sizes = directory.values(offsets), directory.values(lengths)
    if len(starts) != len(sizes):
        raise ValueError('不完整的 TIFF 像素数据')
    # Retain baseline, tile, palette, JPEG tables, ICC and YCbCr properties.
    # Directory pointers into layers, other pages and EXIF are unnecessary here.
    keep = {254,255,256,257,258,259,262,263,264,265,266,273,274,277,278,279,280,281,
            282,283,284,286,287,290,291,292,293,296,301,317,318,319,320,321,322,323,
            324,325,332,333,334,336,337,338,339,340,341,342,347,529,530,531,532,34675}
    kept = [v for k,v in directory.entries.items() if k in keep]
    ranges = list(zip(starts, sizes))
    for entry in kept:
        size = directory.size(entry)
        if size > 16 * 1024**2:
            raise ValueError('TIFF 色彩或像素索引超出内存预算')
        if size > directory.word:
            ranges.append((directory.number(entry[-directory.word:]), size))
    end = stream.seek(0, 2)
    if sum(length for _,length in ranges) > end + 16 * 1024**2:
        raise ValueError('无效的 TIFF 像素范围')
    with TemporaryFile() as canvas:
        canvas.write(directory.header[:16 if directory.wide else 8])
        canvas.seek(directory.offset)
        canvas.write(len(kept).to_bytes(directory.count_size, directory.endian))
        canvas.writelines(kept)
        canvas.write(bytes(directory.word))
        for offset, length in ranges:
            if offset + length > end:
                raise ValueError('不完整的 TIFF 文件')
            stream.seek(offset)
            canvas.seek(offset)
            while length:
                chunk = stream.read(min(length, 256 * 1024))
                if not chunk:
                    raise ValueError('TIFF 像素数据已截断')
                canvas.write(chunk)
                length -= len(chunk)
        canvas.seek(0)
        yield canvas
