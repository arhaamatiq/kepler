"""Fetch EOS-Bench master scenarios from Hugging Face as compact Problems.

The dataset ships 7-day scenarios as multi-gigabyte JSON files inside solid 7z
archives. Nothing is written to disk except the result: the archive is read
over HTTP range requests, decompressed as a stream, and parsed incrementally
into a ScenarioConverter.

    python -m kepler.data.fetch output_s20.7z --out data/eosbench

Scenario data is licensed CC BY 4.0 by the EOS-Bench authors.
"""

from __future__ import annotations

import argparse
import io
import time
import urllib.request
from collections import OrderedDict
from pathlib import Path

import ijson
import py7zr

from kepler.eosbench import ScenarioConverter

DATASET_URL = "https://huggingface.co/datasets/Ethan19YQ/EOS-Bench/resolve/main/"


class RangeFile(io.RawIOBase):
    """Read-only seekable view of a remote file, fetched in cached blocks."""

    def __init__(self, url: str, block: int = 8 << 20, keep: int = 4) -> None:
        with urllib.request.urlopen(urllib.request.Request(url, method="HEAD")) as r:
            self.url = r.url  # follow the redirect to the storage host once
            self.size = int(r.headers["Content-Length"])
        self.block, self.keep, self.pos = block, keep, 0
        self.cache: OrderedDict[int, bytes] = OrderedDict()
        self.fetched = 0

    def seekable(self) -> bool:
        return True

    def readable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self.pos, io.SEEK_END: self.size}[whence]
        self.pos = base + offset
        return self.pos

    def read(self, n: int = -1) -> bytes:
        if n < 0:
            n = self.size - self.pos
        out = bytearray()
        while n > 0 and self.pos < self.size:
            index, offset = divmod(self.pos, self.block)
            chunk = self._block(index)[offset : offset + n]
            out += chunk
            self.pos += len(chunk)
            n -= len(chunk)
        return bytes(out)

    def _block(self, index: int) -> bytes:
        if index in self.cache:
            self.cache.move_to_end(index)
            return self.cache[index]
        lo = index * self.block
        hi = min(self.size, lo + self.block) - 1
        request = urllib.request.Request(self.url, headers={"Range": f"bytes={lo}-{hi}"})
        for attempt in range(5):
            try:
                with urllib.request.urlopen(request, timeout=120) as r:
                    data = r.read()
                break
            except OSError:
                if attempt == 4:
                    raise
                time.sleep(2**attempt)
        self.fetched += len(data)
        self.cache[index] = data
        if len(self.cache) > self.keep:
            self.cache.popitem(last=False)
        return data


class _ScenarioSink(py7zr.Py7zIO):
    """Receives one decompressed scenario file and converts it as bytes arrive."""

    PREFIXES = ("metadata", "satellites.item", "missions.item", "observation_windows.item")

    def __init__(self, name: str) -> None:
        self.name = name
        self.converter: ScenarioConverter | None = None
        self.bytes = 0
        self._items = {p: ijson.sendable_list() for p in self.PREFIXES}
        self._parsers = [ijson.items_coro(self._items[p], p, use_float=True) for p in self.PREFIXES]

    def write(self, data: bytes | bytearray) -> int:
        self.bytes += len(data)
        for parser in self._parsers:
            parser.send(bytes(data))
        self._drain()
        return len(data)

    def _drain(self) -> None:
        items = self._items
        for meta in items["metadata"]:
            self.converter = ScenarioConverter(Path(self.name).stem, meta)
        for sat in items["satellites.item"]:
            self.converter.add_satellite(sat)
        for mission in items["missions.item"]:
            self.converter.add_mission(mission)
        for group in items["observation_windows.item"]:
            self.converter.add_window_group(group)
        for pending in items.values():
            del pending[:]

    def read(self, size: int | None = None) -> bytes:
        return b""

    def seek(self, offset: int, whence: int = 0) -> int:
        return 0

    def flush(self) -> None:
        pass

    def size(self) -> int:
        return self.bytes


class _SinkFactory(py7zr.WriterFactory):
    def __init__(self) -> None:
        self.sinks: list[_ScenarioSink] = []

    def create(self, filename: str) -> py7zr.Py7zIO:
        self.sinks.append(_ScenarioSink(filename))
        return self.sinks[-1]


def fetch_archive(archive: str, out_dir: Path, members: list[str] | None = None) -> list[Path]:
    """Convert every scenario in a dataset archive (or just `members`)."""
    remote = RangeFile(DATASET_URL + archive)
    factory = _SinkFactory()
    with py7zr.SevenZipFile(remote, "r") as z:
        names = [n for n in z.getnames() if n.endswith(".json")]
        targets = [n for n in names if members is None or Path(n).stem in members]
        z.extract(targets=targets, factory=factory)

    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for sink in factory.sinks:
        if sink.converter is None:
            continue
        for parser in sink._parsers:
            parser.close()
        problem = sink.converter.build()
        path = out_dir / f"{Path(sink.name).stem}.npz"
        problem.save(path)
        written.append(path)
        print(
            f"{path.name}: {problem.n_sats} satellites, {problem.n_tasks} tasks, "
            f"{problem.n_windows} windows, {sink.bytes / 1e6:.0f} MB of JSON -> "
            f"{path.stat().st_size / 1e6:.2f} MB"
        )
    return written


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("archive", help="archive name in the dataset, e.g. output_s20.7z")
    ap.add_argument("--members", nargs="*", help="scenario file stems; default is all")
    ap.add_argument("--out", type=Path, default=Path("data/eosbench"))
    args = ap.parse_args()
    started = time.perf_counter()
    fetch_archive(args.archive, args.out, args.members)
    print(f"done in {time.perf_counter() - started:.0f} s")


if __name__ == "__main__":
    main()
