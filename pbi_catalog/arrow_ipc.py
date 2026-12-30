"""
Pure-Python stdlib Apache Arrow IPC Stream Reader (LZ4_FRAME + Dictionary Encoding)
and Power BI Service VertiPaq Model Size Builder.

Zero external dependencies (no pyarrow required). Enforces strict byte and row caps
and raises `ArrowIpcError` on malformed payloads, unsupported codecs, or unknown types.
"""

from __future__ import annotations

import collections
import struct
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .vpax_parser import bytes_to_mb

MAX_ARROW_STREAM_BYTES = 64 * 1024 * 1024
MAX_DECOMPRESSED_BUFFER_BYTES = 128 * 1024 * 1024
MAX_ARROW_ROWS = 1_000_000

_LZ4_FRAME_MAGIC = b"\x04\x22\x4d\x18"
_ARROW_CONTINUATION = 0xFFFFFFFF

_INT_FMT = {8: "b", 16: "h", 32: "i", 64: "q"}
_FLOAT_FMT = {1: "f", 2: "d"}


class ArrowIpcError(ValueError):
    """Raised when an Arrow IPC stream is truncated, oversized, or uses an unsupported type/codec."""


@dataclass
class ArrowTable:
    columns: list[str]
    rows: list[dict[str, Any]]
    metadata: dict[str, str]

    @property
    def is_error(self) -> bool:
        for k, v in self.metadata.items():
            if k.strip().lower() == "iserror" and str(v).strip().lower() in ("true", "1", "yes"):
                return True
        return False

    @property
    def error_message(self) -> str:
        if not self.is_error:
            return ""
        parts: list[str] = []
        for k, v in self.metadata.items():
            if k.strip().lower() in ("errormessage", "error", "message", "errorcode") and str(v).strip():
                parts.append(str(v).strip())
        if not parts and self.rows:
            for val in self.rows[0].values():
                if val is not None and str(val).strip():
                    parts.append(str(val).strip())
        return "; ".join(parts)[:300] or "Power BI Service returned IsError=true in Arrow schema metadata."


def decompress_lz4_frame(data: bytes, max_output_bytes: int = MAX_DECOMPRESSED_BUFFER_BYTES) -> bytes:
    """Decompress a single LZ4 Frame (magic 0x184D2204) using only Python stdlib with strict size caps."""
    if len(data) < 7 or data[:4] != _LZ4_FRAME_MAGIC:
        raise ArrowIpcError("Invalid LZ4 frame header magic.")
    flg = data[4]
    if (flg >> 6) != 1:
        raise ArrowIpcError(f"Unsupported LZ4 frame version bits: {flg >> 6}.")
    has_content_size = bool(flg & 8)
    has_dict_id = bool(flg & 1)
    has_block_checksum = bool(flg & 16)
    pos = 6 + (8 if has_content_size else 0) + (4 if has_dict_id else 0) + 1
    if pos > len(data):
        raise ArrowIpcError("Truncated LZ4 frame descriptor.")

    out = bytearray()
    while True:
        if pos + 4 > len(data):
            raise ArrowIpcError("Truncated LZ4 block header.")
        (blk_hdr,) = struct.unpack_from("<I", data, pos)
        pos += 4
        if blk_hdr == 0:
            return bytes(out)
        is_raw = bool(blk_hdr >> 31)
        blk_len = blk_hdr & 0x7FFFFFFF
        if pos + blk_len > len(data):
            raise ArrowIpcError("Truncated LZ4 block payload.")
        blk = data[pos : pos + blk_len]
        pos += blk_len + (4 if has_block_checksum else 0)
        if is_raw:
            if len(out) + len(blk) > max_output_bytes:
                raise ArrowIpcError(f"Decompressed LZ4 buffer exceeds limit ({max_output_bytes} bytes).")
            out.extend(blk)
            continue

        i = 0
        blen = len(blk)
        while i < blen:
            tok = blk[i]
            i += 1
            lit_len = tok >> 4
            if lit_len == 15:
                while True:
                    if i >= blen:
                        raise ArrowIpcError("Truncated LZ4 literal length.")
                    c = blk[i]
                    i += 1
                    lit_len += c
                    if c != 255:
                        break
            if i + lit_len > blen:
                raise ArrowIpcError("Truncated LZ4 literal bytes.")
            if len(out) + lit_len > max_output_bytes:
                raise ArrowIpcError(f"Decompressed LZ4 buffer exceeds limit ({max_output_bytes} bytes).")
            out.extend(blk[i : i + lit_len])
            i += lit_len
            if i >= blen:
                break
            if i + 2 > blen:
                raise ArrowIpcError("Truncated LZ4 match offset.")
            offset = blk[i] | (blk[i + 1] << 8)
            i += 2
            match_len = tok & 15
            if match_len == 15:
                while True:
                    if i >= blen:
                        raise ArrowIpcError("Truncated LZ4 match length.")
                    c = blk[i]
                    i += 1
                    match_len += c
                    if c != 255:
                        break
            match_len += 4
            start = len(out) - offset
            if offset <= 0 or start < 0:
                raise ArrowIpcError(f"Invalid LZ4 back-reference offset ({offset}).")
            if len(out) + match_len > max_output_bytes:
                raise ArrowIpcError(f"Decompressed LZ4 buffer exceeds limit ({max_output_bytes} bytes).")
            for k in range(match_len):
                out.append(out[start + k])


class _FbTable:
    """Minimal bounds-checked FlatBuffers table accessor."""

    __slots__ = ("buf", "pos", "vtable", "vlen")

    def __init__(self, buf: bytes, pos: int) -> None:
        if pos < 0 or pos + 4 > len(buf):
            raise ArrowIpcError("FlatBuffers table pointer out of bounds.")
        self.buf = buf
        self.pos = pos
        voff = struct.unpack_from("<i", buf, pos)[0]
        self.vtable = pos - voff
        if self.vtable < 0 or self.vtable + 4 > len(buf):
            raise ArrowIpcError("FlatBuffers vtable pointer out of bounds.")
        self.vlen = struct.unpack_from("<H", buf, self.vtable)[0]

    def field_off(self, idx: int) -> int:
        q = 4 + 2 * idx
        if q + 2 > self.vlen or self.vtable + q + 2 > len(self.buf):
            return 0
        return struct.unpack_from("<H", self.buf, self.vtable + q)[0]

    def num(self, idx: int, fmt: str, default: Any = 0) -> Any:
        off = self.field_off(idx)
        if not off:
            return default
        p = self.pos + off
        sz = struct.calcsize("<" + fmt)
        if p < 0 or p + sz > len(self.buf):
            raise ArrowIpcError("FlatBuffers scalar out of bounds.")
        return struct.unpack_from("<" + fmt, self.buf, p)[0]

    def ref(self, idx: int) -> int | None:
        off = self.field_off(idx)
        if not off:
            return None
        p = self.pos + off
        if p < 0 or p + 4 > len(self.buf):
            raise ArrowIpcError("FlatBuffers offset out of bounds.")
        target = p + struct.unpack_from("<I", self.buf, p)[0]
        if target < 0 or target > len(self.buf):
            raise ArrowIpcError("FlatBuffers target out of bounds.")
        return target

    def table(self, idx: int) -> _FbTable | None:
        r = self.ref(idx)
        return _FbTable(self.buf, r) if r is not None else None

    def string(self, idx: int) -> str:
        r = self.ref(idx)
        if r is None:
            return ""
        if r + 4 > len(self.buf):
            raise ArrowIpcError("FlatBuffers string length out of bounds.")
        slen = struct.unpack_from("<I", self.buf, r)[0]
        if r + 4 + slen > len(self.buf):
            raise ArrowIpcError("FlatBuffers string payload out of bounds.")
        return self.buf[r + 4 : r + 4 + slen].decode("utf-8", errors="replace")

    def vec(self, idx: int) -> tuple[int, int]:
        r = self.ref(idx)
        if r is None:
            return 0, 0
        if r + 4 > len(self.buf):
            raise ArrowIpcError("FlatBuffers vector length out of bounds.")
        count = struct.unpack_from("<I", self.buf, r)[0]
        return r + 4, count

    def tables(self, idx: int) -> list[_FbTable]:
        arr, count = self.vec(idx)
        if arr + 4 * count > len(self.buf):
            raise ArrowIpcError("FlatBuffers table vector out of bounds.")
        out: list[_FbTable] = []
        for k in range(count):
            elem_p = arr + 4 * k
            out.append(_FbTable(self.buf, elem_p + struct.unpack_from("<I", self.buf, elem_p)[0]))
        return out


def _int_fmt(type_tbl: _FbTable | None) -> str:
    if type_tbl is None:
        raise ArrowIpcError("Missing Arrow Int type table.")
    width = type_tbl.num(0, "i", 32)
    base = _INT_FMT.get(width)
    if base is None:
        raise ArrowIpcError(f"Unsupported Arrow integer bitWidth: {width}.")
    signed = bool(type_tbl.num(1, "?", False))
    return base if signed else base.upper()


def _decode_batch(
    md: bytes,
    hdr: _FbTable,
    body: bytes,
    fields_spec: list[tuple[int, _FbTable | None]],
    max_decompressed_bytes: int,
) -> list[list[Any]]:
    nrows = int(hdr.num(0, "q", 0))
    if nrows < 0 or nrows > MAX_ARROW_ROWS:
        raise ArrowIpcError(f"Arrow batch row count out of safe bounds: {nrows}.")
    buf_arr, buf_cnt = hdr.vec(2)
    if buf_arr + 16 * buf_cnt > len(md):
        raise ArrowIpcError("Arrow RecordBatch buffer descriptors out of bounds.")
    comp = hdr.table(3)

    buffers: list[bytes] = []
    total_decomp = 0
    for k in range(buf_cnt):
        off, blen = struct.unpack_from("<qq", md, buf_arr + 16 * k)
        if off < 0 or blen < 0 or off + blen > len(body):
            raise ArrowIpcError(f"Arrow buffer slice out of bounds (offset={off}, len={blen}).")
        chunk = body[off : off + blen]
        if comp is not None and blen > 0:
            codec = comp.num(0, "b", 0)
            if codec != 0:
                raise ArrowIpcError(f"Unsupported Arrow body compression codec id: {codec} (only LZ4_FRAME=0 supported).")
            if blen < 8:
                raise ArrowIpcError("Truncated compressed Arrow buffer header.")
            (uncomp_len,) = struct.unpack_from("<q", chunk, 0)
            if uncomp_len == -1:
                chunk = chunk[8:]
            else:
                if uncomp_len < 0 or total_decomp + uncomp_len > max_decompressed_bytes:
                    raise ArrowIpcError(f"Decompressed Arrow buffer size ({uncomp_len}) exceeds cap.")
                chunk = decompress_lz4_frame(chunk[8:], max_output_bytes=max_decompressed_bytes - total_decomp)
        total_decomp += len(chunk)
        if total_decomp > max_decompressed_bytes:
            raise ArrowIpcError(f"Total decompressed Arrow buffers exceed cap ({max_decompressed_bytes} bytes).")
        buffers.append(chunk)

    cols_out: list[list[Any]] = []
    bi = 0
    for ty_id, ty_tbl in fields_spec:
        if bi >= len(buffers):
            raise ArrowIpcError("Missing Arrow validity buffer.")
        vbuf = buffers[bi]
        if vbuf and len(vbuf) * 8 < nrows:
            raise ArrowIpcError(f"Truncated Arrow validity bitmap ({len(vbuf)} bytes for {nrows} rows).")
        valid = [True if not vbuf else bool((vbuf[i >> 3] >> (i & 7)) & 1) for i in range(nrows)]
        if ty_id in (5, 20):  # Utf8 (5) / LargeUtf8 (20)
            if bi + 2 >= len(buffers):
                raise ArrowIpcError("Missing Arrow Utf8 offset/data buffers.")
            off_fmt = "i" if ty_id == 5 else "q"
            off_sz = struct.calcsize("<" + off_fmt)
            if nrows > 0 and len(buffers[bi + 1]) < (nrows + 1) * off_sz:
                raise ArrowIpcError("Truncated Arrow Utf8 offsets buffer.")
            offsets = struct.unpack_from(f"<{nrows + 1}{off_fmt}", buffers[bi + 1]) if nrows else (0,)
            data_buf = buffers[bi + 2]
            bi += 3
            dlen = len(data_buf)
            vals = []
            for i in range(nrows):
                s_off = offsets[i]
                e_off = offsets[i + 1]
                if s_off < 0 or e_off < s_off or e_off > dlen:
                    raise ArrowIpcError(f"Invalid Arrow Utf8 offsets ({s_off}..{e_off} for {dlen} bytes).")
                vals.append(data_buf[s_off:e_off].decode("utf-8", errors="replace"))
        elif ty_id == 1:  # Null
            bi += 1
            vals = [None] * nrows
        else:
            if bi + 1 >= len(buffers):
                raise ArrowIpcError(f"Missing Arrow data buffer for type id {ty_id}.")
            data_buf = buffers[bi + 1]
            bi += 2
            if ty_id == 6:  # Bool
                if nrows > 0 and len(data_buf) * 8 < nrows:
                    raise ArrowIpcError(f"Truncated Arrow Bool buffer ({len(data_buf)} bytes for {nrows} rows).")
                vals = [bool((data_buf[i >> 3] >> (i & 7)) & 1) for i in range(nrows)]
            elif ty_id == 7:  # Decimal (128-bit or 256-bit little-endian signed int scaled by 10^-scale)
                scale = int(ty_tbl.num(1, "i", 0)) if ty_tbl else 0
                bit_w = int(ty_tbl.num(2, "i", 128)) if ty_tbl else 128
                step = bit_w // 8
                if step not in (16, 32):
                    raise ArrowIpcError(f"Unsupported Arrow Decimal bitWidth: {bit_w}.")
                if len(data_buf) < nrows * step:
                    raise ArrowIpcError("Truncated Arrow Decimal buffer.")
                denom = 10 ** scale if scale > 0 else 1
                vals = [
                    (int.from_bytes(data_buf[i * step : (i + 1) * step], "little", signed=True) / denom)
                    if scale > 0
                    else int.from_bytes(data_buf[i * step : (i + 1) * step], "little", signed=True)
                    for i in range(nrows)
                ]
            else:
                if ty_id == 2:  # Int
                    fmt = _int_fmt(ty_tbl)
                elif ty_id == 3:  # FloatingPoint
                    prec = ty_tbl.num(0, "h", 2) if ty_tbl else 2
                    fmt = _FLOAT_FMT.get(prec)
                    if fmt is None:
                        raise ArrowIpcError(f"Unsupported Arrow FloatingPoint precision: {prec}.")
                elif ty_id == 8:  # Date
                    unit = ty_tbl.num(0, "h", 1) if ty_tbl else 1
                    fmt = "i" if unit == 0 else "q"
                elif ty_id == 10:  # Timestamp
                    fmt = "q"
                else:
                    raise ArrowIpcError(f"Unsupported Arrow field type id: {ty_id}.")
                elem_sz = struct.calcsize("<" + fmt)
                if nrows > 0 and len(data_buf) < nrows * elem_sz:
                    raise ArrowIpcError(f"Truncated Arrow primitive buffer for type id {ty_id}.")
                vals = list(struct.unpack_from(f"<{nrows}{fmt}", data_buf)) if nrows else []
        cols_out.append([vals[i] if valid[i] else None for i in range(nrows)])
    return cols_out


def read_arrow_ipc_stream(
    raw: bytes,
    *,
    max_stream_bytes: int = MAX_ARROW_STREAM_BYTES,
    max_decompressed_bytes: int = MAX_DECOMPRESSED_BUFFER_BYTES,
) -> list[ArrowTable]:
    """Parse one or more Arrow IPC stream tables from raw response bytes."""
    if not isinstance(raw, (bytes, bytearray)):
        raise ArrowIpcError("Arrow IPC input must be bytes.")
    if len(raw) > max_stream_bytes:
        raise ArrowIpcError(f"Arrow IPC response ({len(raw)} bytes) exceeds cap ({max_stream_bytes} bytes).")

    try:
        return _read_arrow_ipc_stream_inner(raw, max_decompressed_bytes=max_decompressed_bytes)
    except ArrowIpcError:
        raise
    except (IndexError, struct.error, ValueError, TypeError) as exc:
        raise ArrowIpcError(f"Malformed Arrow IPC stream: {exc}") from exc


def _read_arrow_ipc_stream_inner(
    raw: bytes,
    *,
    max_decompressed_bytes: int = MAX_DECOMPRESSED_BUFFER_BYTES,
) -> list[ArrowTable]:

    pos = 0
    total_len = len(raw)
    tables: list[ArrowTable] = []
    fields: list[tuple[str, int, _FbTable | None, int | None]] = []
    dict_types: dict[int, tuple[int, _FbTable | None]] = {}
    dict_values: dict[int, list[Any]] = {}

    while pos + 8 <= total_len:
        cont, md_len = struct.unpack_from("<II", raw, pos)
        if cont != _ARROW_CONTINUATION:
            raise ArrowIpcError(f"Invalid Arrow IPC continuation marker: 0x{cont:08x}.")
        pos += 8
        if md_len == 0:
            continue
        if pos + md_len > total_len:
            raise ArrowIpcError("Truncated Arrow IPC message metadata.")
        md = raw[pos : pos + md_len]
        pos += md_len
        if len(md) < 4:
            raise ArrowIpcError("Malformed Arrow IPC metadata block.")
        msg = _FbTable(md, struct.unpack_from("<I", md, 0)[0])
        hdr_type = msg.num(1, "B", 0)
        hdr = msg.table(2)
        body_len = int(msg.num(3, "q", 0))
        if body_len < 0 or pos + body_len > total_len:
            raise ArrowIpcError(f"Truncated Arrow IPC message body (expected {body_len} bytes).")
        body = raw[pos : pos + body_len]
        pos += body_len
        if hdr is None:
            raise ArrowIpcError(f"Missing Arrow IPC header table for message type {hdr_type}.")

        if hdr_type == 1:  # Schema
            fields = []
            dict_types = {}
            dict_values = {}
            for fld in hdr.tables(1):
                f_name = fld.string(0)
                f_ty = fld.num(2, "B", 0)
                f_tbl = fld.table(3)
                d_enc = fld.table(4)
                did: int | None = None
                if d_enc is not None:
                    did = int(d_enc.num(0, "q", 0))
                    dict_types[did] = (f_ty, f_tbl)
                    f_ty = 2  # Int index
                    f_tbl = d_enc.table(1)
                fields.append((f_name, f_ty, f_tbl, did))
            meta_dict: dict[str, str] = {}
            for kv in hdr.tables(2):
                k = kv.string(0)
                if k:
                    meta_dict[k] = kv.string(1)
            tables.append(ArrowTable(columns=[f[0] for f in fields], rows=[], metadata=meta_dict))

        elif hdr_type == 2:  # DictionaryBatch
            did = int(hdr.num(0, "q", 0))
            if did not in dict_types:
                raise ArrowIpcError(f"Unknown Arrow dictionary id: {did}.")
            d_data = hdr.table(1)
            if d_data is None:
                raise ArrowIpcError("Missing Arrow DictionaryBatch data table.")
            vals = _decode_batch(md, d_data, body, [dict_types[did]], max_decompressed_bytes)[0]
            if hdr.num(2, "?", False):
                dict_values[did] = dict_values.get(did, []) + vals
            else:
                dict_values[did] = vals

        elif hdr_type == 3:  # RecordBatch
            if not tables:
                raise ArrowIpcError("Arrow RecordBatch encountered before Schema.")
            col_lists = _decode_batch(md, hdr, body, [(f[1], f[2]) for f in fields], max_decompressed_bytes)
            resolved_cols: list[list[Any]] = []
            for f_spec, col_vals in zip(fields, col_lists):
                did = f_spec[3]
                if did is not None:
                    d_arr = dict_values.get(did)
                    if d_arr is None:
                        raise ArrowIpcError(f"Missing dictionary values for dictionary id {did}.")
                    d_len = len(d_arr)
                    resolved: list[Any] = []
                    for idx in col_vals:
                        if idx is None:
                            resolved.append(None)
                        elif not isinstance(idx, int) or idx < 0 or idx >= d_len:
                            raise ArrowIpcError(f"Arrow dictionary index {idx!r} out of range (0..{d_len - 1}).")
                        else:
                            resolved.append(d_arr[idx])
                    resolved_cols.append(resolved)
                else:
                    resolved_cols.append(col_vals)
            col_names = tables[-1].columns
            if len(tables[-1].rows) + (len(resolved_cols[0]) if resolved_cols else 0) > MAX_ARROW_ROWS:
                raise ArrowIpcError(f"Arrow table exceeds max row limit ({MAX_ARROW_ROWS}).")
            tables[-1].rows.extend(dict(zip(col_names, row_vals)) for row_vals in zip(*resolved_cols))

        else:
            raise ArrowIpcError(f"Unsupported Arrow IPC message type: {hdr_type}.")

    return tables


def _norm_key(col_name: str) -> str:
    s = str(col_name or "").strip()
    if s.startswith("[") and s.endswith("]"):
        s = s[1:-1].strip()
    return s.upper()


def _norm_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for r in rows:
        if isinstance(r, dict):
            out.append({_norm_key(k): v for k, v in r.items()})
    return out


def _safe_int(val: Any) -> int:
    if val is None or val == "":
        return 0
    try:
        return int(round(float(val)))
    except (TypeError, ValueError):
        return 0


def _is_internal_storage_table(table_id: str) -> bool:
    u = (table_id or "").strip().upper()
    return u.startswith(("H$", "U$", "R$"))


def _clean_dim_and_col_name(raw_table_id: str, raw_col_id: str, dim_name: str = "", attr_name: str = "") -> tuple[str, str]:
    tname = (dim_name or "").strip()
    if not tname:
        tname = str(raw_table_id or "").strip()
        # Strip VertiPaq internal table suffixes like "Sales (123)" if no DIMENSION_NAME provided
        if tname.endswith(")") and " (" in tname:
            head, tail = tname.rsplit(" (", 1)
            if tail[:-1].isdigit():
                tname = head
    cname = (attr_name or "").strip()
    if not cname:
        cname = str(raw_col_id or "").strip()
        if cname.endswith(")") and " (" in cname:
            head, tail = cname.rsplit(" (", 1)
            if tail[:-1].isdigit():
                cname = head
    return tname, cname


def build_service_size_metrics(
    columns_rows: list[dict[str, Any]],
    segments_rows: list[dict[str, Any]],
    *,
    model_name: str = "",
    measured_at: str = "",
) -> dict[str, Any]:
    """Combine `INFO.STORAGETABLECOLUMNS()` and `INFO.STORAGETABLECOLUMNSEGMENTS()` into `source='service'` metrics.

    Rules:
    - Join both outputs on `(TABLE_ID, COLUMN_ID)`.
    - Column size = `DICTIONARY_SIZE` + sum(`USED_SIZE`).
    - `TABLE_ID` starting with `H$`, `U$`, or `R$` does NOT count towards any column,
      but DOES count towards the model total size.
    - Table row count = sum of `RECORDS_COUNT` per column (max across columns on the table).
    - Cardinality and RI violations are NOT returned by these INFO functions and remain `None` (never `0`).
    """
    col_rows = _norm_rows(columns_rows)
    seg_rows = _norm_rows(segments_rows)

    seg_used_by_key: dict[tuple[str, str], int] = collections.defaultdict(int)
    seg_records_by_key: dict[tuple[str, str], int] = collections.defaultdict(int)
    seg_dim_by_tid: dict[str, str] = {}
    seg_internal_total_bytes = 0
    seg_hier_bytes = 0
    seg_rel_bytes = 0

    for sr in seg_rows:
        tid = str(sr.get("TABLE_ID") or "").strip()
        cid = str(sr.get("COLUMN_ID") or "").strip()
        used = max(0, _safe_int(sr.get("USED_SIZE")))
        recs = max(0, _safe_int(sr.get("RECORDS_COUNT")))
        dnm = str(sr.get("DIMENSION_NAME") or "").strip()
        if tid and dnm and tid not in seg_dim_by_tid:
            seg_dim_by_tid[tid] = dnm

        if _is_internal_storage_table(tid):
            seg_internal_total_bytes += used
            if tid.upper().startswith(("H$", "U$")):
                seg_hier_bytes += used
            elif tid.upper().startswith("R$"):
                seg_rel_bytes += used
            continue

        if tid and cid:
            seg_used_by_key[(tid, cid)] += used
            seg_records_by_key[(tid, cid)] += recs

    col_meta_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    internal_dict_bytes = 0
    for cr in col_rows:
        tid = str(cr.get("TABLE_ID") or "").strip()
        cid = str(cr.get("COLUMN_ID") or "").strip()
        dsz = max(0, _safe_int(cr.get("DICTIONARY_SIZE")))
        if _is_internal_storage_table(tid):
            internal_dict_bytes += dsz
            if tid.upper().startswith(("H$", "U$")):
                seg_hier_bytes += dsz
            elif tid.upper().startswith("R$"):
                seg_rel_bytes += dsz
            continue
        if not tid or not cid:
            continue
        key = (tid, cid)
        prev = col_meta_by_key.get(key)
        if prev is None:
            col_meta_by_key[key] = {
                "table_id": tid,
                "column_id": cid,
                "dimension_name": str(cr.get("DIMENSION_NAME") or seg_dim_by_tid.get(tid) or "").strip(),
                "attribute_name": str(cr.get("ATTRIBUTE_NAME") or "").strip(),
                "column_type": str(cr.get("COLUMN_TYPE") or "").strip(),
                "dictionary_size_bytes": dsz,
            }
        else:
            prev["dictionary_size_bytes"] += dsz

    # Include segment-only user columns if any weren't listed in STORAGETABLECOLUMNS
    for (tid, cid) in seg_used_by_key:
        if (tid, cid) not in col_meta_by_key:
            col_meta_by_key[(tid, cid)] = {
                "table_id": tid,
                "column_id": cid,
                "dimension_name": seg_dim_by_tid.get(tid) or "",
                "attribute_name": "",
                "column_type": "",
                "dictionary_size_bytes": 0,
            }

    tables_out: dict[str, dict[str, Any]] = {}
    columns_out: dict[str, dict[str, Any]] = {}
    table_row_candidates: dict[str, list[int]] = collections.defaultdict(list)
    total_data_bytes = 0
    total_dict_bytes = 0

    for (tid, cid), cm in col_meta_by_key.items():
        used_sz = seg_used_by_key.get((tid, cid), 0)
        dict_sz = cm["dictionary_size_bytes"]
        col_tot = dict_sz + used_sz
        recs = seg_records_by_key.get((tid, cid), 0)
        tname, cname = _clean_dim_and_col_name(tid, cid, cm["dimension_name"], cm["attribute_name"])
        if not tname:
            continue

        if recs > 0:
            table_row_candidates[tname].append(recs)

        trec = tables_out.setdefault(
            tname,
            {
                "table": tname,
                "row_count": None,
                "total_size_bytes": 0,
                "total_size_mb": 0.0,
                "data_size_bytes": 0,
                "dictionary_size_bytes": 0,
                "hierarchy_size_bytes": None,
                "ri_violations": None,
                "pct_of_model": 0.0,
            },
        )
        trec["total_size_bytes"] += col_tot
        trec["data_size_bytes"] += used_sz
        trec["dictionary_size_bytes"] += dict_sz
        total_data_bytes += used_sz
        total_dict_bytes += dict_sz

        # Skip synthetic RowNumber columns from user-facing column dict (still counted in table/model total)
        if not cname or cname.startswith("RowNumber-") or cm["column_type"].upper() == "ROWNUMBER":
            continue

        ref_key = f"{tname}[{cname}]"
        if ref_key in columns_out:
            columns_out[ref_key]["total_size_bytes"] += col_tot
            columns_out[ref_key]["data_size_bytes"] += used_sz
            columns_out[ref_key]["dictionary_size_bytes"] += dict_sz
            columns_out[ref_key]["total_size_mb"] = bytes_to_mb(columns_out[ref_key]["total_size_bytes"])
        else:
            columns_out[ref_key] = {
                "table": tname,
                "column": cname,
                "ref": ref_key,
                "cardinality": None,
                "encoding": "",
                "total_size_bytes": col_tot,
                "total_size_mb": bytes_to_mb(col_tot),
                "data_size_bytes": used_sz,
                "dictionary_size_bytes": dict_sz,
                "hierarchy_size_bytes": None,
                "pct_of_model": 0.0,
                "pct_of_table": 0.0,
            }

    internal_overhead_bytes = seg_internal_total_bytes + internal_dict_bytes
    total_model_bytes = total_data_bytes + total_dict_bytes + internal_overhead_bytes
    max_table_rows: int | None = None

    for tname, trec in tables_out.items():
        cands = table_row_candidates.get(tname) or []
        if cands:
            rc = max(cands)
            trec["row_count"] = rc
            if max_table_rows is None or rc > max_table_rows:
                max_table_rows = rc
        trec["total_size_mb"] = bytes_to_mb(trec["total_size_bytes"])
        trec["pct_of_model"] = round((trec["total_size_bytes"] / total_model_bytes) * 100.0, 2) if total_model_bytes > 0 else 0.0

    for cinfo in columns_out.values():
        cinfo["pct_of_model"] = round((cinfo["total_size_bytes"] / total_model_bytes) * 100.0, 2) if total_model_bytes > 0 else 0.0
        t_tot = (tables_out.get(cinfo["table"]) or {}).get("total_size_bytes") or 0
        cinfo["pct_of_table"] = round((cinfo["total_size_bytes"] / t_tot) * 100.0, 2) if t_tot > 0 else 0.0

    ts_now = measured_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "source": "service",
        "source_label": "Model size (Power BI Service)",
        "is_ram": True,
        "file_name": "",
        "model_name_hint": model_name,
        "imported_at": ts_now,
        "model": {
            "total_size_bytes": total_model_bytes,
            "total_size_mb": bytes_to_mb(total_model_bytes),
            "data_size_bytes": total_data_bytes,
            "dictionary_size_bytes": total_dict_bytes,
            "hierarchy_size_bytes": seg_hier_bytes if seg_hier_bytes > 0 else None,
            "relationship_size_bytes": seg_rel_bytes if seg_rel_bytes > 0 else None,
            "internal_overhead_bytes": internal_overhead_bytes,
            "table_count": len(tables_out),
            "column_count": len(columns_out),
            "max_table_rows": max_table_rows,
            "ri_violations_count": None,
            "partition_modes": [],
        },
        "tables": tables_out,
        "columns": columns_out,
        "relationships": [],
    }
