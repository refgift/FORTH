"""
Ash wordsets — Forth-2012 oriented optional sets.

Ash is a *subset* system: CORE-ish kernel lives in ash.py; this module
attaches named wordsets the standard documents as optional.

  EXCEPTION   CATCH THROW
  FILE        OPEN-FILE READ-LINE INCLUDE-FILE …
  FLOATING    separate FP stack, F+, F., >FLOAT …
  FACILITY    MS PAGE TIME&DATE KEY?
  DOUBLE      D+ D- D. (pairs on data stack)
  STRING      COMPARE /STRING -TRAILING
  MEMORY      ALLOCATE FREE RESIZE
  TOOLS-EXT   WORDSETS ENVIRONMENT? [IF] …
  HOST        ARGV ARGC EXIT-CODE (command line / return codes)

Not a paid ANSI/ISO claim — a practical map of those documents onto Ash.
"""

from __future__ import annotations

import math
import os
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Tuple

if TYPE_CHECKING:
    from ash import Ash, Word

# ior codes (subset of common usage; 0 = success)
IOR_OK = 0
IOR_FAIL = -1
IOR_NOT_FOUND = -2
IOR_EOF = -3


class ThrowSignal(Exception):
    """EXCEPTION wordset: non-local exit with a throw code."""

    def __init__(self, code: int):
        self.code = int(code)
        super().__init__(f"THROW {self.code}")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _flag(v: bool) -> int:
    return -1 if v else 0


def install_all(vm: "Ash") -> None:
    install_exception(vm)
    install_file(vm)
    install_floating(vm)
    install_facility(vm)
    install_double(vm)
    install_string(vm)
    install_memory(vm)
    install_core_extra(vm)
    install_tools_ext(vm)
    install_host(vm)
    install_environment(vm)


def _p(vm: "Ash", name: str, fn: Callable, *, immediate: bool = False, doc: str = "", wordset: str = "") -> None:
    w = vm.define(name, fn, immediate=immediate, doc=doc)
    w.wordset = wordset  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# EXCEPTION
# ---------------------------------------------------------------------------

def install_exception(vm: "Ash") -> None:
    ws = "EXCEPTION"

    def _catch(v: "Ash") -> None:
        # ( xt -- n )  0 = xt finished clean; else throw code
        # Duck-type xt: running as `python3 ash.py` makes Word == __main__.Word
        # while `from ash import Word` is a second class object.
        from ash import AshError
        xt = v.pop()
        if not (hasattr(xt, "name") and hasattr(xt, "body")):
            raise AshError("CATCH needs an xt")
        saved_ds = len(v.ds)
        saved_rs = len(v.rs)
        saved_fs = len(v.fs)
        saved_state = v.state
        saved_current = v.current
        saved_control = list(v._control)
        try:
            v.execute(xt)
            v.push(0)
        except ThrowSignal as t:
            del v.ds[saved_ds:]
            del v.rs[saved_rs:]
            del v.fs[saved_fs:]
            v.state = saved_state
            v.current = saved_current
            v._control = saved_control
            v.quit_flag = False
            v.push(t.code)

    def _throw(v: "Ash") -> None:
        code = int(v.pop())
        if code == 0:
            return
        raise ThrowSignal(code)

    def _abort(v: "Ash") -> None:
        v.ds.clear()
        v.rs.clear()
        v.fs.clear()
        raise ThrowSignal(-1)

    def _abort_quote(v: "Ash") -> None:
        # ABORT"  ( flag -- )  compile-time parse
        if v.input_pos < len(v.input_buf) and v.input_buf[v.input_pos] == " ":
            v.input_pos += 1
        msg = v.parse_until('"', required=True, what='ABORT"')
        if v.state == "compile":
            v.compile_cell(("lit-string", msg or ""))
            v.compile_cell(v.dict["(ABORT\")"])
        else:
            flag = v.pop()
            if flag:
                print(msg or "", file=sys.stderr)
                v.ds.clear()
                v.rs.clear()
                raise ThrowSignal(-2)

    def _abort_quote_runtime(v: "Ash") -> None:
        msg = v.pop()
        flag = v.pop()
        if flag:
            print(str(msg), file=sys.stderr)
            v.ds.clear()
            v.rs.clear()
            raise ThrowSignal(-2)

    _p(vm, "CATCH", _catch, doc="( xt -- n )", wordset=ws)
    _p(vm, "THROW", _throw, doc="( n -- )", wordset=ws)
    # replace ABORT if present
    _p(vm, "ABORT", _abort, doc="( -- ) THROW -1", wordset=ws)
    _p(vm, '(ABORT")', _abort_quote_runtime, doc="( flag c-addr -- )", wordset=ws)
    _p(vm, 'ABORT"', _abort_quote, immediate=True, doc='( flag -- )', wordset=ws)
    vm.wordsets_present.add(ws)


# ---------------------------------------------------------------------------
# FILE
# ---------------------------------------------------------------------------

def install_file(vm: "Ash") -> None:
    ws = "FILE"
    # fileid 1..  maps to dict entry
    vm.files = {}  # type: ignore[attr-defined]
    vm._next_fid = 1  # type: ignore[attr-defined]

    def _new_fid(v: "Ash", fobj, path: str, mode: str) -> int:
        fid = v._next_fid  # type: ignore[attr-defined]
        v._next_fid = fid + 1  # type: ignore[attr-defined]
        v.files[fid] = {"f": fobj, "path": path, "mode": mode}  # type: ignore[attr-defined]
        return fid

    def _open_mode(fam: int) -> str:
        # fam bits: we use simple constants R/O W/O R/W BIN
        bin_flag = bool(fam & 8)
        base = fam & 7
        if base == 1:  # R/O
            m = "rb" if bin_flag else "r"
        elif base == 2:  # W/O
            m = "wb" if bin_flag else "w"
        else:  # R/W
            m = "r+b" if bin_flag else "r+"
        return m

    def _ro(v: "Ash") -> None:
        v.push(1)
    def _wo(v: "Ash") -> None:
        v.push(2)
    def _rw(v: "Ash") -> None:
        v.push(3)
    def _bin(v: "Ash") -> None:
        v.push(int(v.pop()) | 8)

    def _open_file(v: "Ash") -> None:
        # ( c-addr u fam -- fileid ior )  we use ( path-str fam -- fileid ior )
        fam = int(v.pop())
        path = str(v.pop())
        # if u was separate counted, allow ( path -- ) style already popped
        try:
            f = open(path, _open_mode(fam), encoding=None if (fam & 8) else "utf-8")
            fid = _new_fid(v, f, path, _open_mode(fam))
            v.push(fid)
            v.push(IOR_OK)
        except FileNotFoundError:
            v.push(0)
            v.push(IOR_NOT_FOUND)
        except Exception:
            v.push(0)
            v.push(IOR_FAIL)

    def _create_file(v: "Ash") -> None:
        fam = int(v.pop())
        path = str(v.pop())
        mode = "wb" if (fam & 8) else "w"
        try:
            f = open(path, mode, encoding=None if (fam & 8) else "utf-8")
            fid = _new_fid(v, f, path, mode)
            v.push(fid)
            v.push(IOR_OK)
        except Exception:
            v.push(0)
            v.push(IOR_FAIL)

    def _close_file(v: "Ash") -> None:
        fid = int(v.pop())
        ent = v.files.pop(fid, None)  # type: ignore[attr-defined]
        if ent is None:
            v.push(IOR_FAIL)
            return
        try:
            ent["f"].close()
            v.push(IOR_OK)
        except Exception:
            v.push(IOR_FAIL)

    def _read_line(v: "Ash") -> None:
        # ( c-addr u1 fileid -- u2 flag ior ) simplified:
        # ( fileid -- line-str flag ior )
        fid = int(v.pop())
        ent = v.files.get(fid)  # type: ignore[attr-defined]
        if ent is None:
            v.push("")
            v.push(0)
            v.push(IOR_FAIL)
            return
        try:
            line = ent["f"].readline()
            if line == "":
                v.push("")
                v.push(0)
                v.push(IOR_OK)  # flag false = EOF
                return
            if line.endswith("\n"):
                line = line[:-1]
            if line.endswith("\r"):
                line = line[:-1]
            v.push(line)
            v.push(-1)
            v.push(IOR_OK)
        except Exception:
            v.push("")
            v.push(0)
            v.push(IOR_FAIL)

    def _write_line(v: "Ash") -> None:
        # ( c-addr u fileid -- ior ) simplified ( str fileid -- ior )
        fid = int(v.pop())
        s = str(v.pop())
        ent = v.files.get(fid)  # type: ignore[attr-defined]
        if ent is None:
            v.push(IOR_FAIL)
            return
        try:
            ent["f"].write(s + "\n")
            v.push(IOR_OK)
        except Exception:
            v.push(IOR_FAIL)

    def _read_file(v: "Ash") -> None:
        # ( u fileid -- str u2 ior ) read up to u chars
        fid = int(v.pop())
        n = int(v.pop())
        ent = v.files.get(fid)  # type: ignore[attr-defined]
        if ent is None:
            v.push("")
            v.push(0)
            v.push(IOR_FAIL)
            return
        try:
            data = ent["f"].read(n)
            if isinstance(data, bytes):
                data = data.decode("utf-8", errors="replace")
            v.push(data)
            v.push(len(data))
            v.push(IOR_OK)
        except Exception:
            v.push("")
            v.push(0)
            v.push(IOR_FAIL)

    def _write_file(v: "Ash") -> None:
        fid = int(v.pop())
        s = str(v.pop())
        ent = v.files.get(fid)  # type: ignore[attr-defined]
        if ent is None:
            v.push(IOR_FAIL)
            return
        try:
            f = ent["f"]
            if "b" in ent["mode"]:
                f.write(s.encode("utf-8"))
            else:
                f.write(s)
            v.push(IOR_OK)
        except Exception:
            v.push(IOR_FAIL)

    def _delete_file(v: "Ash") -> None:
        path = str(v.pop())
        try:
            os.remove(path)
            v.push(IOR_OK)
        except FileNotFoundError:
            v.push(IOR_NOT_FOUND)
        except Exception:
            v.push(IOR_FAIL)

    def _rename_file(v: "Ash") -> None:
        new = str(v.pop())
        old = str(v.pop())
        try:
            os.rename(old, new)
            v.push(IOR_OK)
        except Exception:
            v.push(IOR_FAIL)

    def _file_size(v: "Ash") -> None:
        fid = int(v.pop())
        ent = v.files.get(fid)  # type: ignore[attr-defined]
        if ent is None:
            v.push(0)
            v.push(IOR_FAIL)
            return
        try:
            pos = ent["f"].tell()
            ent["f"].seek(0, 2)
            size = ent["f"].tell()
            ent["f"].seek(pos)
            v.push(size)
            v.push(IOR_OK)
        except Exception:
            v.push(0)
            v.push(IOR_FAIL)

    def _include_file(v: "Ash") -> None:
        # ( fileid -- )
        from ash import AshError
        fid = int(v.pop())
        ent = v.files.get(fid)  # type: ignore[attr-defined]
        if ent is None:
            raise AshError("INCLUDE-FILE: bad fileid")
        try:
            pos = ent["f"].tell()
            ent["f"].seek(0)
            text = ent["f"].read()
            ent["f"].seek(pos)
            if isinstance(text, bytes):
                text = text.decode("utf-8")
            saved = (v.input_buf, v.input_pos, v.line_no, v.source_name, v.state)
            try:
                v.interpret_line(text, source=ent["path"])
            finally:
                v.input_buf, v.input_pos, v.line_no, v.source_name, v.state = saved
        except AshError:
            raise
        except Exception as e:
            raise AshError(f"INCLUDE-FILE: {e}")

    def _included(v: "Ash") -> None:
        # ( path -- ) open R/O, include, close
        path = str(v.pop())
        v.include_file(path)

    def _require(v: "Ash") -> None:
        path = str(v.pop())
        key = str(Path(path).resolve()) if Path(path).exists() else path
        if key in v._required:  # type: ignore[attr-defined]
            return
        v.include_file(path)
        v._required.add(key)  # type: ignore[attr-defined]

    def _required(v: "Ash") -> None:
        # ( path -- ) mark as required without loading if already
        path = str(v.pop())
        key = str(Path(path).resolve()) if Path(path).exists() else path
        if key not in v._required:  # type: ignore[attr-defined]
            v.include_file(path)
            v._required.add(key)  # type: ignore[attr-defined]

    _p(vm, "R/O", _ro, doc="( -- fam )", wordset=ws)
    _p(vm, "W/O", _wo, doc="( -- fam )", wordset=ws)
    _p(vm, "R/W", _rw, doc="( -- fam )", wordset=ws)
    _p(vm, "BIN", _bin, doc="( fam1 -- fam2 )", wordset=ws)
    _p(vm, "OPEN-FILE", _open_file, doc="( path fam -- fileid ior )", wordset=ws)
    _p(vm, "CREATE-FILE", _create_file, doc="( path fam -- fileid ior )", wordset=ws)
    _p(vm, "CLOSE-FILE", _close_file, doc="( fileid -- ior )", wordset=ws)
    _p(vm, "READ-LINE", _read_line, doc="( fileid -- str flag ior )", wordset=ws)
    _p(vm, "WRITE-LINE", _write_line, doc="( str fileid -- ior )", wordset=ws)
    _p(vm, "READ-FILE", _read_file, doc="( u fileid -- str u2 ior )", wordset=ws)
    _p(vm, "WRITE-FILE", _write_file, doc="( str fileid -- ior )", wordset=ws)
    _p(vm, "DELETE-FILE", _delete_file, doc="( path -- ior )", wordset=ws)
    _p(vm, "RENAME-FILE", _rename_file, doc="( old new -- ior )", wordset=ws)
    _p(vm, "FILE-SIZE", _file_size, doc="( fileid -- u ior )", wordset=ws)
    _p(vm, "INCLUDED", _included, doc="( path -- )", wordset=ws)
    _p(vm, "INCLUDE-FILE", _include_file, doc="( fileid -- )", wordset=ws)
    _p(vm, "REQUIRE", _require, doc="( path -- ) include once", wordset=ws)
    _p(vm, "REQUIRED", _required, doc="( path -- )", wordset=ws)
    vm.wordsets_present.add(ws)
    vm.wordsets_present.add("FILE-EXT")


# ---------------------------------------------------------------------------
# FLOATING
# ---------------------------------------------------------------------------

def install_floating(vm: "Ash") -> None:
    ws = "FLOATING"
    vm.fs = []  # type: ignore[attr-defined]  # floating-point stack
    vm.float_precision = 6  # type: ignore[attr-defined]

    def fpush(v: "Ash", x: float) -> None:
        v.fs.append(float(x))

    def fpop(v: "Ash") -> float:
        if not v.fs:
            from ash import StackUnderflow
            raise StackUnderflow("float stack underflow")
        return v.fs.pop()

    def fpeek(v: "Ash", n: int = 0) -> float:
        if len(v.fs) <= n:
            from ash import StackUnderflow
            raise StackUnderflow("float stack underflow")
        return v.fs[-(n + 1)]

    vm.fpush = fpush  # type: ignore[attr-defined]
    vm.fpop = fpop  # type: ignore[attr-defined]

    def _fdrop(v: "Ash") -> None:
        fpop(v)
    def _fdup(v: "Ash") -> None:
        fpush(v, fpeek(v))
    def _fswap(v: "Ash") -> None:
        a, b = fpop(v), fpop(v)
        fpush(v, a)
        fpush(v, b)
    def _fover(v: "Ash") -> None:
        fpush(v, fpeek(v, 1))
    def _frot(v: "Ash") -> None:
        c, b, a = fpop(v), fpop(v), fpop(v)
        fpush(v, b)
        fpush(v, c)
        fpush(v, a)
    def _fdepth(v: "Ash") -> None:
        v.push(len(v.fs))

    def _fbin(op: Callable) -> Callable:
        def fn(v: "Ash") -> None:
            b, a = fpop(v), fpop(v)
            fpush(v, op(a, b))
        return fn

    def _fnegate(v: "Ash") -> None:
        fpush(v, -fpop(v))
    def _fabs(v: "Ash") -> None:
        fpush(v, abs(fpop(v)))
    def _fmin(v: "Ash") -> None:
        fpush(v, min(fpop(v), fpop(v)))
    def _fmax(v: "Ash") -> None:
        fpush(v, max(fpop(v), fpop(v)))

    def _f0eq(v: "Ash") -> None:
        v.push(_flag(fpop(v) == 0.0))
    def _f0lt(v: "Ash") -> None:
        v.push(_flag(fpop(v) < 0.0))
    def _flt(v: "Ash") -> None:
        b, a = fpop(v), fpop(v)
        v.push(_flag(a < b))
    def _feq(v: "Ash") -> None:
        b, a = fpop(v), fpop(v)
        v.push(_flag(a == b))

    def _fstore(v: "Ash") -> None:
        addr = int(v.pop())
        v._here_mem[addr] = fpop(v)
    def _ffetch(v: "Ash") -> None:
        addr = int(v.pop())
        fpush(v, float(v._here_mem.get(addr, 0.0)))

    def _fconstant(v: "Ash") -> None:
        name = v.word()
        if not name:
            from ash import CompileError
            raise CompileError("FCONSTANT needs a name")
        val = fpop(v)
        def body(vv: "Ash", _val=val) -> None:
            fpush(vv, _val)
        w = v.define(name, body, doc=f"( -- r ) r={val}")
        w.wordset = ws  # type: ignore[attr-defined]

    def _fvariable(v: "Ash") -> None:
        name = v.word()
        if not name:
            from ash import CompileError
            raise CompileError("FVARIABLE needs a name")
        addr = v.allot(1)
        v._here_mem[addr] = 0.0
        def body(vv: "Ash", _addr=addr) -> None:
            vv.push(_addr)
        w = v.define(name, body, doc="( -- addr )")
        w.wordset = ws  # type: ignore[attr-defined]

    def _fdot(v: "Ash") -> None:
        x = fpop(v)
        prec = v.float_precision  # type: ignore[attr-defined]
        print(f"{x:.{prec}f}", end=" ")

    def _fsdot(v: "Ash") -> None:
        x = fpop(v)
        print(f"{x:e}", end=" ")

    def _fedot(v: "Ash") -> None:
        x = fpop(v)
        print(f"{x:E}", end=" ")

    def _stof(v: "Ash") -> None:
        fpush(v, float(v.pop()))
    def _ftos(v: "Ash") -> None:
        v.push(int(fpop(v)))
    def _ftod(v: "Ash") -> None:
        # single cell approx
        v.push(int(fpop(v)))
    def _dtof(v: "Ash") -> None:
        fpush(v, float(v.pop()))

    def _tofloat(v: "Ash") -> None:
        # ( str -- flag ) parse to float stack
        s = str(v.pop()).strip()
        try:
            fpush(v, float(s))
            v.push(-1)
        except ValueError:
            v.push(0)

    def _floor(v: "Ash") -> None:
        fpush(v, math.floor(fpop(v)))
    def _fround(v: "Ash") -> None:
        fpush(v, round(fpop(v)))
    def _fsqrt(v: "Ash") -> None:
        fpush(v, math.sqrt(fpop(v)))
    def _fsin(v: "Ash") -> None:
        fpush(v, math.sin(fpop(v)))
    def _fcos(v: "Ash") -> None:
        fpush(v, math.cos(fpop(v)))
    def _ftan(v: "Ash") -> None:
        fpush(v, math.tan(fpop(v)))
    def _fln(v: "Ash") -> None:
        fpush(v, math.log(fpop(v)))
    def _flog(v: "Ash") -> None:
        fpush(v, math.log10(fpop(v)))
    def _fexp(v: "Ash") -> None:
        fpush(v, math.exp(fpop(v)))
    def _fpow(v: "Ash") -> None:
        b, a = fpop(v), fpop(v)
        fpush(v, a ** b)
    def _fdot_s(v: "Ash") -> None:
        items = " ".join(str(x) for x in v.fs)
        print(f"F<{len(v.fs)}> {items}")

    def _precision(v: "Ash") -> None:
        v.push(v.float_precision)  # type: ignore[attr-defined]
    def _set_precision(v: "Ash") -> None:
        v.float_precision = int(v.pop())  # type: ignore[attr-defined]

    def _floats(v: "Ash") -> None:
        v.push(int(v.pop()) * 1)
    def _float_plus(v: "Ash") -> None:
        v.push(int(v.pop()) + 1)

    _p(vm, "FDROP", _fdrop, doc="( F: r -- )", wordset=ws)
    _p(vm, "FDUP", _fdup, doc="( F: r -- r r )", wordset=ws)
    _p(vm, "FSWAP", _fswap, doc="( F: r1 r2 -- r2 r1 )", wordset=ws)
    _p(vm, "FOVER", _fover, doc="( F: r1 r2 -- r1 r2 r1 )", wordset=ws)
    _p(vm, "FROT", _frot, doc="( F: r1 r2 r3 -- r2 r3 r1 )", wordset=ws)
    _p(vm, "FDEPTH", _fdepth, doc="( -- n )", wordset=ws)
    _p(vm, "F+", _fbin(lambda a, b: a + b), doc="( F: r1 r2 -- r3 )", wordset=ws)
    _p(vm, "F-", _fbin(lambda a, b: a - b), doc="( F: r1 r2 -- r3 )", wordset=ws)
    _p(vm, "F*", _fbin(lambda a, b: a * b), doc="( F: r1 r2 -- r3 )", wordset=ws)
    _p(vm, "F/", _fbin(lambda a, b: a / b), doc="( F: r1 r2 -- r3 )", wordset=ws)
    _p(vm, "FNEGATE", _fnegate, doc="( F: r1 -- r2 )", wordset=ws)
    _p(vm, "FABS", _fabs, doc="( F: r1 -- r2 )", wordset=ws)
    _p(vm, "FMIN", _fmin, doc="( F: r1 r2 -- r3 )", wordset=ws)
    _p(vm, "FMAX", _fmax, doc="( F: r1 r2 -- r3 )", wordset=ws)
    _p(vm, "F0=", _f0eq, doc="( -- flag ) ( F: r -- )", wordset=ws)
    _p(vm, "F0<", _f0lt, doc="( -- flag ) ( F: r -- )", wordset=ws)
    _p(vm, "F<", _flt, doc="( -- flag ) ( F: r1 r2 -- )", wordset=ws)
    _p(vm, "F=", _feq, doc="( -- flag ) ( F: r1 r2 -- )", wordset=ws)
    _p(vm, "F!", _fstore, doc="( addr -- ) ( F: r -- )", wordset=ws)
    _p(vm, "F@", _ffetch, doc="( addr -- ) ( F: -- r )", wordset=ws)
    _p(vm, "FCONSTANT", _fconstant, doc="( F: r -- )", wordset=ws)
    _p(vm, "FVARIABLE", _fvariable, doc="( -- )", wordset=ws)
    _p(vm, "F.", _fdot, doc="( F: r -- )", wordset=ws)
    _p(vm, "FS.", _fsdot, doc="( F: r -- )", wordset=ws)
    _p(vm, "FE.", _fedot, doc="( F: r -- )", wordset=ws)
    _p(vm, "S>F", _stof, doc="( n -- ) ( F: -- r )", wordset=ws)
    _p(vm, "F>S", _ftos, doc="( -- n ) ( F: r -- )", wordset=ws)
    _p(vm, "D>F", _dtof, doc="( d -- ) ( F: -- r )", wordset=ws)
    _p(vm, "F>D", _ftod, doc="( -- d ) ( F: r -- )", wordset=ws)
    _p(vm, ">FLOAT", _tofloat, doc="( str -- flag )", wordset=ws)
    _p(vm, "FLOOR", _floor, doc="( F: r1 -- r2 )", wordset=ws)
    _p(vm, "FROUND", _fround, doc="( F: r1 -- r2 )", wordset=ws)
    _p(vm, "FSQRT", _fsqrt, doc="( F: r1 -- r2 )", wordset="FLOATING-EXT")
    _p(vm, "FSIN", _fsin, doc="( F: r1 -- r2 )", wordset="FLOATING-EXT")
    _p(vm, "FCOS", _fcos, doc="( F: r1 -- r2 )", wordset="FLOATING-EXT")
    _p(vm, "FTAN", _ftan, doc="( F: r1 -- r2 )", wordset="FLOATING-EXT")
    _p(vm, "FLN", _fln, doc="( F: r1 -- r2 )", wordset="FLOATING-EXT")
    _p(vm, "FLOG", _flog, doc="( F: r1 -- r2 )", wordset="FLOATING-EXT")
    _p(vm, "FEXP", _fexp, doc="( F: r1 -- r2 )", wordset="FLOATING-EXT")
    _p(vm, "F**", _fpow, doc="( F: r1 r2 -- r3 )", wordset="FLOATING-EXT")
    _p(vm, "F.S", _fdot_s, doc="( -- )", wordset=ws)
    _p(vm, "PRECISION", _precision, doc="( -- u )", wordset="FLOATING-EXT")
    _p(vm, "SET-PRECISION", _set_precision, doc="( u -- )", wordset="FLOATING-EXT")
    _p(vm, "FLOATS", _floats, doc="( n1 -- n2 )", wordset=ws)
    _p(vm, "FLOAT+", _float_plus, doc="( addr1 -- addr2 )", wordset=ws)
    vm.wordsets_present.add(ws)
    vm.wordsets_present.add("FLOATING-EXT")


# ---------------------------------------------------------------------------
# FACILITY
# ---------------------------------------------------------------------------

def install_facility(vm: "Ash") -> None:
    ws = "FACILITY"

    def _ms(v: "Ash") -> None:
        time.sleep(int(v.pop()) / 1000.0)

    def _page(v: "Ash") -> None:
        print("\033[2J\033[H", end="")

    def _time_date(v: "Ash") -> None:
        t = time.localtime()
        v.push(t.tm_sec)
        v.push(t.tm_min)
        v.push(t.tm_hour)
        v.push(t.tm_mday)
        v.push(t.tm_mon)
        v.push(t.tm_year)

    def _key_q(v: "Ash") -> None:
        # non-blocking not portable without termios; report false
        v.push(0)

    def _at_xy(v: "Ash") -> None:
        y = int(v.pop())
        x = int(v.pop())
        print(f"\033[{y+1};{x+1}H", end="")

    _p(vm, "MS", _ms, doc="( u -- ) wait u ms", wordset=ws)
    _p(vm, "PAGE", _page, doc="( -- ) clear screen", wordset=ws)
    _p(vm, "TIME&DATE", _time_date, doc="( -- sec min hour day month year )", wordset=ws)
    _p(vm, "KEY?", _key_q, doc="( -- flag )", wordset=ws)
    _p(vm, "AT-XY", _at_xy, doc="( col row -- )", wordset=ws)
    vm.wordsets_present.add(ws)


# ---------------------------------------------------------------------------
# DOUBLE (pairs on data stack; Python int is already wide — pragmatic pairs)
# ---------------------------------------------------------------------------

def install_double(vm: "Ash") -> None:
    ws = "DOUBLE"

    def _dplus(v: "Ash") -> None:
        # ( d1 d2 -- d3 ) each d is lo hi; we use single wide int as one cell "double"
        # Pragmatic: ( a b -- a+b ) treated as double-width single cell
        b, a = v.pop(), v.pop()
        v.push(a + b)

    def _dminus(v: "Ash") -> None:
        b, a = v.pop(), v.pop()
        v.push(a - b)

    def _dnegate(v: "Ash") -> None:
        v.push(-v.pop())

    def _dabs(v: "Ash") -> None:
        v.push(abs(v.pop()))

    def _d0eq(v: "Ash") -> None:
        v.push(_flag(v.pop() == 0))

    def _d0lt(v: "Ash") -> None:
        v.push(_flag(v.pop() < 0))

    def _deq(v: "Ash") -> None:
        v.push(_flag(v.pop() == v.pop()))

    def _dlt(v: "Ash") -> None:
        b, a = v.pop(), v.pop()
        v.push(_flag(a < b))

    def _ddot(v: "Ash") -> None:
        print(v.pop(), end=" ")

    def _stwo_d(v: "Ash") -> None:
        # S>D ( n -- d ) identity for wide cells
        pass

    def _d_to_s(v: "Ash") -> None:
        pass

    def _mstar(v: "Ash") -> None:
        b, a = v.pop(), v.pop()
        v.push(a * b)

    def _two_constant(v: "Ash") -> None:
        name = v.word()
        if not name:
            from ash import CompileError
            raise CompileError("2CONSTANT needs a name")
        # ( x1 x2 -- ) store as pair values pushed in order
        x2, x1 = v.pop(), v.pop()
        def body(vv: "Ash", a=x1, b=x2) -> None:
            vv.push(a)
            vv.push(b)
        w = v.define(name, body, doc="( -- x1 x2 )")
        w.wordset = ws  # type: ignore[attr-defined]

    def _two_variable(v: "Ash") -> None:
        name = v.word()
        if not name:
            from ash import CompileError
            raise CompileError("2VARIABLE needs a name")
        addr = v.allot(2)
        def body(vv: "Ash", _addr=addr) -> None:
            vv.push(_addr)
        w = v.define(name, body, doc="( -- addr )")
        w.wordset = ws  # type: ignore[attr-defined]

    def _two_fetch(v: "Ash") -> None:
        addr = int(v.pop())
        v.push(v._here_mem.get(addr, 0))
        v.push(v._here_mem.get(addr + 1, 0))

    def _two_store(v: "Ash") -> None:
        addr = int(v.pop())
        x2, x1 = v.pop(), v.pop()
        v._here_mem[addr] = x1
        v._here_mem[addr + 1] = x2

    def _two_over(v: "Ash") -> None:
        # ( a b c d -- a b c d a b )
        d, c, b, a = v.pop(), v.pop(), v.pop(), v.pop()
        v.push(a); v.push(b); v.push(c); v.push(d); v.push(a); v.push(b)

    _p(vm, "D+", _dplus, doc="( d1 d2 -- d3 )", wordset=ws)
    _p(vm, "D-", _dminus, doc="( d1 d2 -- d3 )", wordset=ws)
    _p(vm, "DNEGATE", _dnegate, doc="( d1 -- d2 )", wordset=ws)
    _p(vm, "DABS", _dabs, doc="( d1 -- d2 )", wordset=ws)
    _p(vm, "D0=", _d0eq, doc="( d -- flag )", wordset=ws)
    _p(vm, "D0<", _d0lt, doc="( d -- flag )", wordset=ws)
    _p(vm, "D=", _deq, doc="( d1 d2 -- flag )", wordset=ws)
    _p(vm, "D<", _dlt, doc="( d1 d2 -- flag )", wordset=ws)
    _p(vm, "D.", _ddot, doc="( d -- )", wordset=ws)
    _p(vm, "S>D", _stwo_d, doc="( n -- d )", wordset=ws)
    _p(vm, "D>S", _d_to_s, doc="( d -- n )", wordset=ws)
    _p(vm, "M*", _mstar, doc="( n1 n2 -- d )", wordset=ws)
    _p(vm, "2CONSTANT", _two_constant, doc="( x1 x2 -- )", wordset=ws)
    _p(vm, "2VARIABLE", _two_variable, doc="( -- )", wordset=ws)
    _p(vm, "2@", _two_fetch, doc="( addr -- x1 x2 )", wordset="CORE")
    _p(vm, "2!", _two_store, doc="( x1 x2 addr -- )", wordset="CORE")
    _p(vm, "2OVER", _two_over, doc="( a b c d -- a b c d a b )", wordset="CORE")
    vm.wordsets_present.add(ws)


# ---------------------------------------------------------------------------
# STRING
# ---------------------------------------------------------------------------

def install_string(vm: "Ash") -> None:
    ws = "STRING"

    def _compare(v: "Ash") -> None:
        b = str(v.pop())
        a = str(v.pop())
        if a == b:
            v.push(0)
        elif a < b:
            v.push(-1)
        else:
            v.push(1)

    def _slash_string(v: "Ash") -> None:
        # ( str n -- str2 ) drop n chars
        n = int(v.pop())
        s = str(v.pop())
        v.push(s[n:] if n >= 0 else s)

    def _trailing(v: "Ash") -> None:
        s = str(v.pop())
        v.push(s.rstrip(" "))

    def _blank(v: "Ash") -> None:
        # ( str -- ) no-op on immutable; push spaces string of len
        n = int(v.pop()) if False else None
        # ANS BLANK fills memory; with string values: ( n -- str )
        pass

    def _search(v: "Ash") -> None:
        # ( str1 str2 -- str3 flag ) find str2 in str1
        needle = str(v.pop())
        hay = str(v.pop())
        i = hay.find(needle)
        if i < 0:
            v.push(hay)
            v.push(0)
        else:
            v.push(hay[i:])
            v.push(-1)

    def _cmove(v: "Ash") -> None:
        # skip — string model differs
        v.pop(); v.pop(); v.pop()

    def _count(v: "Ash") -> None:
        # ( str -- str len ) 
        s = str(v.pop())
        v.push(s)
        v.push(len(s))

    def _place(v: "Ash") -> None:
        # ( str addr -- ) store string in cell mem as python str
        addr = int(v.pop())
        s = str(v.pop())
        v._here_mem[addr] = s

    _p(vm, "COMPARE", _compare, doc="( s1 s2 -- n )", wordset=ws)
    _p(vm, "/STRING", _slash_string, doc="( s n -- s2 )", wordset=ws)
    _p(vm, "-TRAILING", _trailing, doc="( s -- s2 )", wordset=ws)
    _p(vm, "SEARCH", _search, doc="( s1 s2 -- s3 flag )", wordset=ws)
    _p(vm, "COUNT", _count, doc="( s -- s u )", wordset="CORE")
    _p(vm, "PLACE", _place, doc="( s addr -- )", wordset=ws)
    vm.wordsets_present.add(ws)


# ---------------------------------------------------------------------------
# MEMORY
# ---------------------------------------------------------------------------

def install_memory(vm: "Ash") -> None:
    ws = "MEMORY"
    vm._heap: Dict[int, Any] = {}  # type: ignore[attr-defined]
    vm._heap_next = 100000  # type: ignore[attr-defined]

    def _allocate(v: "Ash") -> None:
        n = int(v.pop())
        addr = v._heap_next  # type: ignore[attr-defined]
        v._heap_next = addr + max(n, 1)  # type: ignore[attr-defined]
        for i in range(max(n, 1)):
            v._here_mem[addr + i] = 0
        v.push(addr)
        v.push(IOR_OK)

    def _free(v: "Ash") -> None:
        _ = int(v.pop())
        v.push(IOR_OK)

    def _resize(v: "Ash") -> None:
        n = int(v.pop())
        addr = int(v.pop())
        # naive: allot new and forget old
        new = v._heap_next  # type: ignore[attr-defined]
        v._heap_next = new + max(n, 1)  # type: ignore[attr-defined]
        for i in range(max(n, 1)):
            v._here_mem[new + i] = v._here_mem.get(addr + i, 0)
        v.push(new)
        v.push(IOR_OK)

    def _fill(v: "Ash") -> None:
        c = v.pop()
        n = int(v.pop())
        addr = int(v.pop())
        for i in range(n):
            v._here_mem[addr + i] = c

    def _erase(v: "Ash") -> None:
        n = int(v.pop())
        addr = int(v.pop())
        for i in range(n):
            v._here_mem[addr + i] = 0

    def _move(v: "Ash") -> None:
        n = int(v.pop())
        src = int(v.pop())
        dst = int(v.pop())
        data = [v._here_mem.get(src + i, 0) for i in range(n)]
        for i, val in enumerate(data):
            v._here_mem[dst + i] = val

    _p(vm, "ALLOCATE", _allocate, doc="( u -- a-addr ior )", wordset=ws)
    _p(vm, "FREE", _free, doc="( a-addr -- ior )", wordset=ws)
    _p(vm, "RESIZE", _resize, doc="( a-addr1 u -- a-addr2 ior )", wordset=ws)
    _p(vm, "FILL", _fill, doc="( addr u c -- )", wordset="CORE")
    _p(vm, "ERASE", _erase, doc="( addr u -- )", wordset="CORE")
    _p(vm, "MOVE", _move, doc="( addr1 addr2 u -- )", wordset="CORE")
    vm.wordsets_present.add(ws)


# ---------------------------------------------------------------------------
# CORE extras often missing
# ---------------------------------------------------------------------------

def install_core_extra(vm: "Ash") -> None:
    ws = "CORE"

    def _bl(v: "Ash") -> None:
        v.push(32)

    def _char(v: "Ash") -> None:
        w = v.word()
        if not w:
            from ash import AshError
            raise AshError("CHAR needs a character")
        v.push(ord(w[0]))

    def _bracket_char(v: "Ash") -> None:
        w = v.word()
        if not w:
            from ash import CompileError
            raise CompileError("[CHAR] needs a character")
        code = ord(w[0])
        if v.state == "compile":
            v.compile_cell(("lit", code))
        else:
            v.push(code)

    def _state(v: "Ash") -> None:
        v.push(-2)  # pseudo-address for STATE

    def _left_bracket(v: "Ash") -> None:
        v.state = "interpret"

    def _right_bracket(v: "Ash") -> None:
        v.state = "compile"

    def _literal(v: "Ash") -> None:
        x = v.pop()
        if v.state != "compile":
            from ash import CompileError
            raise CompileError("LITERAL only while compiling")
        v.compile_cell(("lit", x))

    def _bracket_tick(v: "Ash") -> None:
        name = v.word()
        if not name:
            from ash import AshError
            raise AshError("['] needs a name")
        w = v.find(name)
        if w is None:
            from ash import UndefinedWord
            raise UndefinedWord(f"undefined word: {name}", word=name)
        if v.state == "compile":
            v.compile_cell(("lit", w))
        else:
            v.push(w)

    def _find(v: "Ash") -> None:
        # ( str -- str 0 | xt 1 | xt -1 )
        name = str(v.pop())
        w = v.find(name)
        if w is None:
            v.push(name)
            v.push(0)
        elif w.immediate:
            v.push(w)
            v.push(1)
        else:
            v.push(w)
            v.push(-1)

    def _evaluate(v: "Ash") -> None:
        text = str(v.pop())
        saved = (v.input_buf, v.input_pos, v.line_no, v.source_name)
        try:
            v.interpret_line(text, source="EVALUATE")
        finally:
            v.input_buf, v.input_pos, v.line_no, v.source_name = saved

    def _postpone(v: "Ash") -> None:
        name = v.word()
        if not name:
            from ash import CompileError
            raise CompileError("POSTPONE needs a name")
        w = v.find(name)
        if w is None:
            from ash import UndefinedWord
            raise UndefinedWord(f"undefined word: {name}", word=name)
        if w.immediate:
            v.compile_cell(w)
        else:
            # compile code that compiles w
            v.compile_cell(("lit", w))
            v.compile_cell(v.dict["COMPILE,"])

    def _compile_comma(v: "Ash") -> None:
        w = v.pop()
        v.compile_cell(w)

    def _dot_paren(v: "Ash") -> None:
        s = v.parse_until(")", required=True, what=".(")
        print(s or "", end="")

    def _source(v: "Ash") -> None:
        v.push(v.input_buf)
        v.push(len(v.input_buf))

    def _to_in(v: "Ash") -> None:
        v.push(-3)  # pseudo addr >IN

    def _source_id(v: "Ash") -> None:
        # 0 = user input, -1 = string, else file
        if v.source_name in ("<repl>", "-c"):
            v.push(0)
        elif v.source_name == "EVALUATE":
            v.push(-1)
        else:
            v.push(1)

    def _refill(v: "Ash") -> None:
        # ( -- flag ) only meaningful for blocks/files; REPL-ish false
        v.push(0)

    def _pad(v: "Ash") -> None:
        if not hasattr(v, "_pad_addr"):
            v._pad_addr = v.allot(84)  # type: ignore[attr-defined]
        v.push(v._pad_addr)  # type: ignore[attr-defined]

    def _accept(v: "Ash") -> None:
        # ( addr +n1 -- +n2 ) simplified: ( +n1 -- str )
        _n = int(v.pop())
        try:
            line = input()
        except EOFError:
            line = ""
        v.push(line[:_n] if _n >= 0 else line)

    def _defer(v: "Ash") -> None:
        name = v.word()
        if not name:
            from ash import CompileError
            raise CompileError("DEFER needs a name")
        holder: List[Any] = [None]
        def body(vv: "Ash", h=holder) -> None:
            if h[0] is None:
                from ash import AshError
                raise AshError(f"DEFER {name} not set")
            vv.execute(h[0])
        w = v.define(name, body, doc="( i*x -- j*x )")
        w._defer_holder = holder  # type: ignore[attr-defined]
        w.wordset = "CORE-EXT"  # type: ignore[attr-defined]

    def _is(v: "Ash") -> None:
        name = v.word()
        if not name:
            from ash import AshError
            raise AshError("IS needs a name")
        w = v.find(name)
        if w is None or not hasattr(w, "_defer_holder"):
            from ash import AshError
            raise AshError(f"{name} is not DEFER")
        xt = v.pop()
        if v.state == "compile":
            v.compile_cell(("lit", xt))
            v.compile_cell(("lit", w))
            v.compile_cell(v.dict["(IS)"])
        else:
            w._defer_holder[0] = xt  # type: ignore[attr-defined]

    def _is_runtime(v: "Ash") -> None:
        w = v.pop()
        xt = v.pop()
        w._defer_holder[0] = xt  # type: ignore[attr-defined]

    def _action_of(v: "Ash") -> None:
        name = v.word()
        w = v.find(name) if name else None
        if w is None or not hasattr(w, "_defer_holder"):
            from ash import AshError
            raise AshError("ACTION-OF needs a DEFER name")
        xt = w._defer_holder[0]  # type: ignore[attr-defined]
        if v.state == "compile":
            v.compile_cell(("lit", xt))
        else:
            v.push(xt)

    def _marker(v: "Ash") -> None:
        name = v.word()
        if not name:
            from ash import CompileError
            raise CompileError("MARKER needs a name")
        snap_order = list(v.order)
        snap_dict = dict(v.dict)
        snap_here = v._here
        def body(vv: "Ash", o=snap_order, d=snap_dict, h=snap_here, n=name.upper()) -> None:
            # restore to before marker (including removing marker)
            vv.order = list(o)
            vv.dict = dict(d)
            vv._here = h
            # remove marker itself if still there
            if n in vv.dict and n not in o:
                pass
        # define marker after snapshot so restoring removes it and newer
        w = v.define(name, body, doc="( -- ) restore dictionary")
        w.wordset = "CORE-EXT"  # type: ignore[attr-defined]

    def _within(v: "Ash") -> None:
        hi = v.pop()
        lo = v.pop()
        n = v.pop()
        v.push(_flag(lo <= n < hi) if lo <= hi else _flag(not (hi <= n < lo)))

    def _dot_r(v: "Ash") -> None:
        width = int(v.pop())
        n = v.pop()
        s = str(n)
        print(s.rjust(width), end=" ")

    def _u_dot(v: "Ash") -> None:
        n = int(v.pop()) & ((1 << 64) - 1)
        print(n, end=" ")

    def _u_lt(v: "Ash") -> None:
        b = int(v.pop()) & ((1 << 64) - 1)
        a = int(v.pop()) & ((1 << 64) - 1)
        v.push(_flag(a < b))

    def _cell(v: "Ash") -> None:
        v.push(1)

    def _chars(v: "Ash") -> None:
        pass  # identity
    def _char_plus(v: "Ash") -> None:
        v.push(int(v.pop()) + 1)

    def _align(v: "Ash") -> None:
        pass
    def _aligned(v: "Ash") -> None:
        pass

    def _move_fill_already():
        pass

    # patch STATE / >IN into @ !
    real_fetch = vm.dict["@"].body
    real_store = vm.dict["!"].body

    def _fetch(v: "Ash") -> None:
        addr = v.peek()
        if addr == -1:  # BASE
            v.pop()
            v.push(v.base)
        elif addr == -2:  # STATE
            v.pop()
            v.push(-1 if v.state == "compile" else 0)
        elif addr == -3:  # >IN
            v.pop()
            v.push(v.input_pos)
        else:
            real_fetch(v)

    def _store(v: "Ash") -> None:
        addr = v.peek()
        if addr == -1:
            v.pop()
            v.base = int(v.pop())
        elif addr == -2:
            v.pop()
            flag = int(v.pop())
            v.state = "compile" if flag else "interpret"
        elif addr == -3:
            v.pop()
            v.input_pos = int(v.pop())
        else:
            real_store(v)

    vm.dict["@"].body = _fetch
    vm.dict["!"].body = _store

    _p(vm, "BL", _bl, doc="( -- 32 )", wordset=ws)
    _p(vm, "CHAR", _char, doc="( -- c )", wordset=ws)
    _p(vm, "[CHAR]", _bracket_char, immediate=True, doc="( -- c )", wordset=ws)
    _p(vm, "STATE", _state, doc="( -- addr )", wordset=ws)
    _p(vm, "[", _left_bracket, immediate=True, doc="( -- ) interpret", wordset=ws)
    _p(vm, "]", _right_bracket, doc="( -- ) compile", wordset=ws)
    _p(vm, "LITERAL", _literal, immediate=True, doc="( x -- )", wordset=ws)
    _p(vm, "[']", _bracket_tick, immediate=True, doc="( -- xt )", wordset=ws)
    _p(vm, "FIND", _find, doc="( str -- str 0 | xt 1 | xt -1 )", wordset=ws)
    _p(vm, "EVALUATE", _evaluate, doc="( str -- )", wordset=ws)
    _p(vm, "POSTPONE", _postpone, immediate=True, doc="( -- )", wordset=ws)
    _p(vm, "COMPILE,", _compile_comma, doc="( xt -- )", wordset=ws)
    _p(vm, ".(", _dot_paren, immediate=True, doc="( -- ) print until )", wordset="CORE-EXT")
    _p(vm, "SOURCE", _source, doc="( -- str u )", wordset=ws)
    _p(vm, ">IN", _to_in, doc="( -- addr )", wordset=ws)
    _p(vm, "SOURCE-ID", _source_id, doc="( -- n )", wordset="CORE-EXT")
    _p(vm, "REFILL", _refill, doc="( -- flag )", wordset="CORE-EXT")
    _p(vm, "PAD", _pad, doc="( -- addr )", wordset="CORE-EXT")
    _p(vm, "ACCEPT", _accept, doc="( +n -- str )", wordset=ws)
    _p(vm, "DEFER", _defer, doc="( -- )", wordset="CORE-EXT")
    _p(vm, "(IS)", _is_runtime, doc="( xt defer-xt -- )", wordset="CORE-EXT")
    _p(vm, "IS", _is, immediate=True, doc="( xt -- )", wordset="CORE-EXT")
    _p(vm, "ACTION-OF", _action_of, immediate=True, doc="( -- xt )", wordset="CORE-EXT")
    _p(vm, "MARKER", _marker, doc="( -- )", wordset="CORE-EXT")
    _p(vm, "WITHIN", _within, doc="( n lo hi -- flag )", wordset="CORE-EXT")
    _p(vm, ".R", _dot_r, doc="( n w -- )", wordset="CORE-EXT")
    _p(vm, "U.", _u_dot, doc="( u -- )", wordset=ws)
    _p(vm, "U<", _u_lt, doc="( u1 u2 -- flag )", wordset=ws)
    _p(vm, "/CELL", _cell, doc="( -- n )", wordset=ws)
    _p(vm, "CHARS", _chars, doc="( n1 -- n2 )", wordset=ws)
    _p(vm, "CHAR+", _char_plus, doc="( addr1 -- addr2 )", wordset=ws)
    _p(vm, "ALIGN", _align, doc="( -- )", wordset=ws)
    _p(vm, "ALIGNED", _aligned, doc="( addr1 -- addr2 )", wordset=ws)

    # CASE OF ENDOF ENDCASE  (Forth-2012)
    # OF equal: drop selector+test, run body; ENDOF skips ENDCASE DROP
    # OF not equal: drop test only, skip to after ENDOF
    # ENDCASE: drop selector (default path)
    def _case(v: "Ash") -> None:
        if v.state != "compile":
            from ash import CompileError
            raise CompileError("CASE only while compiling")
        v._control.append(("case", []))

    def _of(v: "Ash") -> None:
        if v.state != "compile" or v.current is None:
            from ash import CompileError
            raise CompileError("OF only while compiling")
        # ( x1 x2 -- )  OVER = leaves ( x1 flag ); = ate x2
        # equal: DROP x1, run body; not equal: keep x1, skip to after ENDOF
        v.compile_cell(v.dict["OVER"])
        v.compile_cell(v.dict["="])
        v.compile_cell(("0branch", None))
        h_fail = len(v.current.body) - 1
        v.compile_cell(v.dict["DROP"])  # equal: drop selector
        v.compile_cell(("branch", None))
        h_to_body = len(v.current.body) - 1
        v.resolve_fwd(h_fail)  # not equal: x1 still on stack
        v.compile_cell(("branch", None))
        h_after_endof = len(v.current.body) - 1
        v.resolve_fwd(h_to_body)
        v._control.append(("of", h_after_endof))

    def _endof(v: "Ash") -> None:
        if not v._control or v._control[-1][0] != "of":
            from ash import CompileError
            raise CompileError("ENDOF without OF")
        _, h_after_endof = v._control.pop()
        v.compile_cell(("branch", None))
        h_past_endcase = len(v.current.body) - 1  # type: ignore[union-attr]
        v.resolve_fwd(h_after_endof)
        for i in range(len(v._control) - 1, -1, -1):
            if v._control[i][0] == "case":
                v._control[i][1].append(h_past_endcase)
                break
        else:
            from ash import CompileError
            raise CompileError("ENDOF without CASE")

    def _endcase(v: "Ash") -> None:
        if not v._control or v._control[-1][0] != "case":
            from ash import CompileError
            raise CompileError("ENDCASE without CASE")
        _, holes = v._control.pop()
        v.compile_cell(v.dict["DROP"])  # default path: drop selector
        end = v.here_code()  # successful OF jumps here (past DROP)
        for h in holes:
            v.resolve_fwd(h, end)

    _p(vm, "CASE", _case, immediate=True, doc="( -- )", wordset="CORE-EXT")
    _p(vm, "OF", _of, immediate=True, doc="( x1 x2 -- | x1 )", wordset="CORE-EXT")
    _p(vm, "ENDOF", _endof, immediate=True, doc="( -- )", wordset="CORE-EXT")
    _p(vm, "ENDCASE", _endcase, immediate=True, doc="( x -- )", wordset="CORE-EXT")

    vm.wordsets_present.add("CORE")
    vm.wordsets_present.add("CORE-EXT")


# ---------------------------------------------------------------------------
# TOOLS-EXT + wordset listing
# ---------------------------------------------------------------------------

def install_tools_ext(vm: "Ash") -> None:
    ws = "TOOLS-EXT"

    def _wordsets(v: "Ash") -> None:
        names = sorted(v.wordsets_present)
        for n in names:
            print(n)
        print(f"({len(names)} wordsets)")

    def _bracket_if(v: "Ash") -> None:
        flag = v.pop()
        if flag:
            return
        # skip until [ELSE] or [THEN], nesting
        depth = 1
        while depth > 0:
            t = v.word()
            if t is None:
                from ash import CompileError
                raise CompileError("unterminated [IF]")
            u = t.upper()
            if u == "[IF]":
                depth += 1
            elif u == "[ELSE]" and depth == 1:
                break
            elif u == "[THEN]":
                depth -= 1

    def _bracket_else(v: "Ash") -> None:
        depth = 1
        while depth > 0:
            t = v.word()
            if t is None:
                from ash import CompileError
                raise CompileError("unterminated [ELSE]")
            u = t.upper()
            if u == "[IF]":
                depth += 1
            elif u == "[THEN]":
                depth -= 1

    def _bracket_then(v: "Ash") -> None:
        pass

    def _defined(v: "Ash") -> None:
        name = v.word()
        v.push(_flag(v.find(name) is not None) if name else 0)

    def _undefined(v: "Ash") -> None:
        name = v.word()
        v.push(_flag(v.find(name) is None) if name else -1)

    def _dump(v: "Ash") -> None:
        n = int(v.pop())
        addr = int(v.pop())
        for i in range(n):
            val = v._here_mem.get(addr + i, 0)
            print(f"{addr+i:04X}: {val}")

    def _q(v: "Ash") -> None:
        addr = int(v.pop())
        print(v._here_mem.get(addr, 0), end=" ")

    _p(vm, "WORDSETS", _wordsets, doc="( -- ) list provided wordsets", wordset=ws)
    _p(vm, "[IF]", _bracket_if, immediate=True, doc="( flag -- )", wordset=ws)
    _p(vm, "[ELSE]", _bracket_else, immediate=True, doc="( -- )", wordset=ws)
    _p(vm, "[THEN]", _bracket_then, immediate=True, doc="( -- )", wordset=ws)
    _p(vm, "[DEFINED]", _defined, immediate=True, doc="( -- flag )", wordset=ws)
    _p(vm, "[UNDEFINED]", _undefined, immediate=True, doc="( -- flag )", wordset=ws)
    _p(vm, "DUMP", _dump, doc="( addr n -- )", wordset="TOOLS")
    _p(vm, "?", _q, doc="( addr -- )", wordset="TOOLS")
    vm.wordsets_present.add("TOOLS")
    vm.wordsets_present.add(ws)


# ---------------------------------------------------------------------------
# HOST — command line & exit codes
# ---------------------------------------------------------------------------

def install_host(vm: "Ash") -> None:
    ws = "HOST"

    def _argc(v: "Ash") -> None:
        v.push(len(v.argv))

    def _argv(v: "Ash") -> None:
        # ( n -- str )
        n = int(v.pop())
        if 0 <= n < len(v.argv):
            v.push(v.argv[n])
        else:
            v.push("")

    def _exit_code(v: "Ash") -> None:
        # ( n -- ) set process exit code and leave
        code = int(v.pop())
        v.exit_code = code
        v.quit_flag = True
        raise SystemExit(code)

    def _bye(v: "Ash") -> None:
        v.quit_flag = True
        raise SystemExit(v.exit_code)

    def _getenv(v: "Ash") -> None:
        key = str(v.pop())
        v.push(os.environ.get(key, ""))

    def _putenv(v: "Ash") -> None:
        val = str(v.pop())
        key = str(v.pop())
        os.environ[key] = val

    def _getcwd(v: "Ash") -> None:
        v.push(os.getcwd())

    def _chdir(v: "Ash") -> None:
        path = str(v.pop())
        try:
            os.chdir(path)
            v.push(-1)
        except Exception:
            v.push(0)

    def _system(v: "Ash") -> None:
        cmd = str(v.pop())
        v.push(os.system(cmd))

    _p(vm, "ARGC", _argc, doc="( -- n )", wordset=ws)
    _p(vm, "ARGV", _argv, doc="( n -- str )", wordset=ws)
    _p(vm, "EXIT-CODE", _exit_code, doc="( n -- ) exit with code", wordset=ws)
    _p(vm, "BYE", _bye, doc="( -- ) exit with EXIT-CODE", wordset="TOOLS")
    _p(vm, "GETENV", _getenv, doc="( key -- val )", wordset=ws)
    _p(vm, "PUTENV", _putenv, doc="( key val -- )", wordset=ws)
    _p(vm, "GETCWD", _getcwd, doc="( -- path )", wordset=ws)
    _p(vm, "CHDIR", _chdir, doc="( path -- flag )", wordset=ws)
    _p(vm, "SYSTEM", _system, doc="( cmd -- code )", wordset=ws)
    # keep SHELL as alias
    if "SHELL" not in vm.dict:
        _p(vm, "SHELL", _system, doc="( cmd -- code )", wordset=ws)
    vm.wordsets_present.add(ws)


# ---------------------------------------------------------------------------
# ENVIRONMENT?
# ---------------------------------------------------------------------------

def install_environment(vm: "Ash") -> None:
    ws = "CORE"
    env: Dict[str, Any] = {
        "/COUNTED-STRING": 255,
        "/HOLD": 80,
        "/PAD": 84,
        "ADDRESS-UNIT-BITS": 8,
        "FLOORED": -1,  # we use // floored for ints
        "MAX-CHAR": 0x10FFFF,
        "MAX-N": 2**63 - 1,
        "MAX-U": 2**64 - 1,
        "MAX-D": 2**63 - 1,
        "MAX-UD": 2**64 - 1,
        "RETURN-STACK-CELLS": 512,
        "STACK-CELLS": 512,
        "FLOATING-STACK": 64,
        "MAX-FLOAT": 1.7976931348623157e+308,
        "WORDLISTS": 1,
        "#LOCALS": 0,
        # wordset presence flags (obsolescent style, still useful)
        "CORE": -1,
        "CORE-EXT": -1,
        "EXCEPTION": -1,
        "FILE": -1,
        "FILE-EXT": -1,
        "FLOATING": -1,
        "FLOATING-EXT": -1,
        "TOOLS": -1,
        "TOOLS-EXT": -1,
        "FACILITY": -1,
        "DOUBLE": -1,
        "STRING": -1,
        "MEMORY": -1,
        "ASH": -1,
        "ASH-VERSION": 200,  # 0.2.0 * 100
    }
    vm._environment = env  # type: ignore[attr-defined]

    def _environment_q(v: "Ash") -> None:
        # ( str -- false | i*x true )
        query = str(v.pop()).upper()
        # allow ( c-addr u ) style if u on stack — already have str
        if query in v._environment:  # type: ignore[attr-defined]
            val = v._environment[query]  # type: ignore[attr-defined]
            v.push(val)
            v.push(-1)
        else:
            v.push(0)

    _p(vm, "ENVIRONMENT?", _environment_q, doc="( str -- false | x true )", wordset=ws)
