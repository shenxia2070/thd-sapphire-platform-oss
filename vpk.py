"""Read and patch VPKs without extracting their large assets."""
import shutil
import struct
import zlib
from pathlib import Path

INLINE_ARCHIVE = 0x7FFF


class VPK:
    def __init__(self, path):
        self.path = Path(path)
        with self.path.open("rb") as stream:
            signature, version, size = struct.unpack("<III", stream.read(12))
            if signature != 0x55AA1234 or version not in (1, 2):
                raise ValueError("Unsupported VPK")
            header = 28 if version == 2 else 12
            self.base = header + size
            stream.seek(header)
            tree = stream.read(size)
        offset = 0

        def string():
            nonlocal offset
            end = tree.index(b"\0", offset)
            value = tree[offset:end].decode("utf-8", errors="surrogateescape")
            offset = end + 1
            return value

        self.entries = {}
        self.archives = {}
        while True:
            ext = string()
            if not ext:
                break
            while True:
                directory = string()
                if not directory:
                    break
                while True:
                    name = string()
                    if not name:
                        break
                    crc, preload, index, start, length, end = struct.unpack_from("<IHHIIH", tree, offset)
                    offset += 18
                    prefix = tree[offset:offset + preload]
                    offset += preload
                    if end != 0xFFFF:
                        raise ValueError("Invalid VPK entry")
                    path = ("" if directory == " " else directory + "/") + name
                    if ext != " ":
                        path += "." + ext
                    self.entries[path] = (crc, start, length, prefix)
                    self.archives[path] = index

    def archive_path(self, index):
        if index == INLINE_ARCHIVE:
            return self.path
        return self.path.with_name(self.path.stem.removesuffix("_dir") + f"_{index:03d}.vpk")

    def payload_lengths(self):
        lengths = {}
        for path, (_, start, length, _) in self.entries.items():
            index = self.archives[path]
            if length:
                lengths[index] = max(lengths.get(index, 0), start + length)
        return lengths

    def archive_offset(self, index):
        return self.base if index == INLINE_ARCHIVE else 0

    def read(self, path):
        crc, start, length, prefix = self.entries[path]
        archive = self.archives[path]
        data = prefix
        if length:
            with self.archive_path(archive).open("rb") as stream:
                stream.seek(self.archive_offset(archive) + start)
                data += stream.read(length)
        if len(data) != len(prefix) + length or zlib.crc32(data) != crc:
            raise ValueError("VPK integrity failure: " + path)
        return data

    def patch(self, replacements, output):
        output = Path(output)
        entries = dict(self.entries)
        archives = dict(self.archives)
        original_size = self.payload_lengths().get(INLINE_ARCHIVE, 0)
        end = original_size
        appended = []
        for path, data in replacements.items():
            entries[path] = (zlib.crc32(data), end, len(data), b"")
            archives[path] = INLINE_ARCHIVE
            end += len(data)
            appended.append(data)
        groups = {}
        for path, entry in entries.items():
            relative = Path(path)
            ext = relative.suffix[1:] or " "
            name = relative.stem if relative.suffix else relative.name
            directory = relative.parent.as_posix()
            directory = " " if directory == "." else directory
            groups.setdefault(ext, {}).setdefault(directory, []).append((name, archives[path], entry))
        tree = bytearray()

        def string(value):
            tree.extend(value.encode("utf-8", errors="surrogateescape") + b"\0")

        for ext, directories in sorted(groups.items()):
            string(ext)
            for directory, files in sorted(directories.items()):
                string(directory)
                for name, archive, (crc, start, length, prefix) in sorted(files):
                    string(name)
                    tree.extend(struct.pack("<IHHIIH", crc, len(prefix), archive, start, length, 0xFFFF))
                    tree.extend(prefix)
                string("")
            string("")
        string("")
        with self.path.open("rb") as source, output.open("xb") as target:
            target.write(struct.pack("<III", 0x55AA1234, 1, len(tree)))
            target.write(tree)
            source.seek(self.base)
            remaining = original_size
            while remaining:
                block = source.read(min(remaining, 1024 * 1024))
                if not block:
                    raise ValueError("Truncated VPK")
                target.write(block)
                remaining -= len(block)
            for data in appended:
                target.write(data)
        result = VPK(output)
        for index, length in result.payload_lengths().items():
            if index != INLINE_ARCHIVE:
                archive = self.archive_path(index)
                if archive.stat().st_size < length:
                    raise ValueError("Truncated VPK archive: " + archive.name)
                shutil.copyfile(archive, result.archive_path(index))
        for path, data in replacements.items():
            if result.read(path) != data:
                raise ValueError("Patch verification failed: " + path)
