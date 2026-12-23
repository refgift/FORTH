#!/usr/bin/env python3
"""
Ash — a resurrected FORTH.

Principles (the two that start everything):
  1. The stack is the whiteboard.  Values live there; words rearrange them.
  2. The dictionary is the language.  Every name is a word; define new ones
     and the language grows under your feet.

Everything else — compilation, control flow, the host bridge — hangs from those two.
"""

from __future__ import annotations

import math
import operator
import os
import sys
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Union
from collections import deque


VERSION = "0.2.0"
BANNER = f"""\
Ash {VERSION} — resurrected FORTH (Forth-2012 subset + wordsets)
  stack is the whiteboard · dictionary is the language
  WORDSETS · ENVIRONMENT? · HELP · BYE
"""


# ---------------------------------------------------------------------------
# Errors — modern: named, located, stack-aware
# ---------------------------------------------------------------------------

class AshError(Exception):
    def __init__(self, message: str, *, word: str | None = None, line: int | None = None):
        self.word = word
        self.line = line
        parts = []
        if line is not None:
            parts.append(f"line {line}")
        if word:
            parts.append(f"in {word}")
        where = f" ({', '.join(parts)})" if parts else ""
        super().__init__(f"{message}{where}")


class StackUnderflow(AshError):
    pass


class UndefinedWord(AshError):
    pass


class CompileError(AshError):
    pass


# ---------------------------------------------------------------------------
# Word — a dictionary entry
# ---------------------------------------------------------------------------

@dataclass
class Word:
    name: str
    # Either a Python callable (primitive) or a list of tokens (colon def).
    body: Any
    immediate: bool = False
    smudge: bool = False          # hidden while being defined (classic)
    doc: str = ""
    source: str = ""              # original text for SEE
    wordset: str = "CORE"         # Forth-2012 wordset label

    def __repr__(self) -> str:
        kind = "imm" if self.immediate else "col" if isinstance(self.body, list) else "prim"
        return f"<Word {self.name} {kind} {self.wordset}>"


# ---------------------------------------------------------------------------
# Virtual machine
# ---------------------------------------------------------------------------

class Ash:
    def __init__(self, argv: Optional[List[str]] = None):
        self.ds: List[Any] = []           # data stack
        self.rs: List[Any] = []           # return stack
        self.fs: List[float] = []         # floating-point stack (FLOATING)
        self.dict: Dict[str, Word] = {}   # name → Word (latest wins)
        self.order: List[str] = []        # definition order for WORDS
        self.base: int = 10
        self.state: str = "interpret"  # interpret | compile
        self.current: Optional[Word] = None
        self.ip: int = 0                  # instruction pointer into colon body
        self.input_buf: str = ""
        self.input_pos: int = 0
        self.line_no: int = 1
        self.source_name: str = "<repl>"
        self.leave_flag: bool = False
        self.quit_flag: bool = False
        self._control: List[tuple] = []   # compile-time control stack
        self._here_mem: Dict[int, Any] = {}  # simple cell memory for VARIABLE
        self._here: int = 1000
        self._strings: Dict[int, str] = {}
        self.argv: List[str] = list(argv or [])
        self.exit_code: int = 0
        self.wordsets_present: set = set()
        self._required: set = set()
        self.files: Dict[int, Any] = {}
        self._next_fid: int = 1
        self.float_precision: int = 6
        self._install_core()
        try:
            from wordsets import install_all
            install_all(self)
        except ImportError:
            pass

    # -- stack helpers -------------------------------------------------------

    def push(self, v: Any) -> None:
        self.ds.append(v)

    def pop(self) -> Any:
        if not self.ds:
            raise StackUnderflow("data stack underflow")
        return self.ds.pop()

    def peek(self, n: int = 0) -> Any:
        if len(self.ds) <= n:
            raise StackUnderflow("data stack underflow")
        return self.ds[-(n + 1)]

    def rpush(self, v: Any) -> None:
        self.rs.append(v)

    def rpop(self) -> Any:
        if not self.rs:
            raise StackUnderflow("return stack underflow")
        return self.rs.pop()

    def depth(self) -> int:
        return len(self.ds)

    # -- dictionary ----------------------------------------------------------

    def define(self, name: str, body: Any, *, immediate: bool = False, doc: str = "", wordset: str = "CORE") -> Word:
        key = name.upper()
        w = Word(name=key, body=body, immediate=immediate, doc=doc, wordset=wordset)
        if key not in self.dict:
            self.order.append(key)
        self.dict[key] = w
        return w

    def find(self, name: str) -> Optional[Word]:
        w = self.dict.get(name.upper())
        if w is None or w.smudge:
            return None
        return w

    def latest(self) -> Optional[Word]:
        for name in reversed(self.order):
            w = self.dict.get(name)
            if w and not w.smudge:
                return w
        return None

    # -- memory (cells) ------------------------------------------------------

    def allot(self, n: int = 1) -> int:
        addr = self._here
        for i in range(n):
            self._here_mem[addr + i] = 0
        self._here += n
        return addr

    # -- tokenizer -----------------------------------------------------------

    def refill_from(self, text: str, *, source: str = "<repl>", line: int = 1) -> None:
        self.input_buf = text
        self.input_pos = 0
        self.source_name = source
        self.line_no = line

    def _skip_ws(self) -> None:
        while self.input_pos < len(self.input_buf):
            c = self.input_buf[self.input_pos]
            if c == "\n":
                self.line_no += 1
                self.input_pos += 1
            elif c.isspace():
                self.input_pos += 1
            else:
                break

    def parse_until(self, delim: str, *, required: bool = False, what: str = "delimiter") -> Optional[str]:
        """Read raw characters until delim. Does not skip leading whitespace."""
        start = self.input_pos
        start_line = self.line_no
        while self.input_pos < len(self.input_buf):
            c = self.input_buf[self.input_pos]
            if c == delim:
                token = self.input_buf[start:self.input_pos]
                self.input_pos += 1  # consume delim
                return token
            if c == "\n":
                self.line_no += 1
            self.input_pos += 1
        if required:
            raise CompileError(
                f"unclosed {what}: expected {delim!r} before end of input",
                line=start_line,
            )
        return self.input_buf[start:] if self.input_pos > start else None

    def skip_line(self) -> None:
        """Consume characters through end of current line (not the newline itself)."""
        while self.input_pos < len(self.input_buf) and self.input_buf[self.input_pos] not in "\n\r":
            self.input_pos += 1

    def word(self, delim: str | None = None) -> Optional[str]:
        """Parse next token. If delim given, read until that character (for strings/comments)."""
        if delim is not None:
            return self.parse_until(delim)

        self._skip_ws()
        if self.input_pos >= len(self.input_buf):
            return None

        # Line comment: \ ...eol   (ANS FORTH CORE EXT)
        # Accept both "\ comment" and a bare "\" token handled by the word.
        if self.input_buf[self.input_pos] == "\\":
            self.skip_line()
            return self.word()

        # Modern line comment: # ...eol (not when it looks like base#digits)
        if self.input_buf[self.input_pos] == "#":
            # alone or "# comment" — if next is digit or letter for base lit, fall through
            nxt = self.input_pos + 1
            if nxt >= len(self.input_buf) or self.input_buf[nxt].isspace() or self.input_buf[nxt] in "\r\n":
                self.skip_line()
                return self.word()

        start = self.input_pos
        while self.input_pos < len(self.input_buf) and not self.input_buf[self.input_pos].isspace():
            self.input_pos += 1
        return self.input_buf[start:self.input_pos]

    def parse_float(self, token: str) -> Optional[float]:
        """Forth-2012: with FLOATING and decimal BASE, r-numbers go to the FP stack."""
        if self.base != 10 or "FLOATING" not in self.wordsets_present:
            return None
        t = token
        if not any(c in t for c in ".eE"):
            return None
        # reject dotted hex-looking tokens already handled elsewhere
        try:
            return float(t)
        except ValueError:
            return None

    def parse_number(self, token: str) -> Optional[int]:
        t = token
        base = self.base
        if t.startswith("0x") or t.startswith("0X"):
            try:
                return int(t, 16)
            except ValueError:
                return None
        if t.startswith("0b") or t.startswith("0B"):
            try:
                return int(t, 2)
            except ValueError:
                return None
        # base prefix: 2#1010  16#FF
        if "#" in t and not t.startswith("#"):
            left, _, right = t.partition("#")
            try:
                b = int(left)
                return int(right, b)
            except ValueError:
                return None
        try:
            return int(t, base)
        except ValueError:
            return None

    # -- outer interpreter ---------------------------------------------------

    def interpret_line(self, text: str, *, source: str = "<repl>") -> None:
        self.refill_from(text, source=source)
        self.quit_flag = False
        while not self.quit_flag:
            token = self.word()
            if token is None:
                break
            self.interpret_token(token)

    def interpret_token(self, token: str) -> None:
        w = self.find(token)
        if w is not None:
            if self.state == "compile" and not w.immediate:
                assert self.current is not None
                self.current.body.append(w)
            else:
                self.execute(w)
            return
        # floating literal → FP stack when FLOATING wordset present
        fnum = self.parse_float(token)
        if fnum is not None:
            if self.state == "compile":
                assert self.current is not None
                self.current.body.append(("flit", fnum))
            else:
                self.fs.append(float(fnum))
            return
        num = self.parse_number(token)
        if num is not None:
            if self.state == "compile":
                assert self.current is not None
                self.current.body.append(("lit", num))
            else:
                self.push(num)
            return
        raise UndefinedWord(f"undefined word: {token}", word=token, line=self.line_no)

    def execute(self, w: Word) -> None:
        body = w.body
        if callable(body):
            body(self)
        elif isinstance(body, list):
            self.run_colon(w)
        else:
            raise AshError(f"bad word body for {w.name}", word=w.name)

    def run_colon(self, w: Word) -> None:
        """Threaded execution of a colon definition."""
        self.rpush(self.ip)
        # save identity of who we are for error messages
        saved_name = getattr(self, "_running", None)
        self._running = w.name
        try:
            body = w.body
            self.ip = 0
            while self.ip < len(body):
                if self.quit_flag:
                    break
                cell = body[self.ip]
                self.ip += 1
                if isinstance(cell, Word):
                    self.execute(cell)
                elif isinstance(cell, tuple):
                    self._run_special(cell)
                else:
                    raise AshError(f"corrupt threaded code in {w.name}", word=w.name)
        finally:
            self._running = saved_name
            if self.rs:
                self.ip = self.rpop()
            else:
                self.ip = 0

    def _run_special(self, cell: tuple) -> None:
        op = cell[0]
        if op == "lit":
            self.push(cell[1])
        elif op == "flit":
            self.fs.append(float(cell[1]))
        elif op == "branch":
            self.ip = cell[1]
        elif op == "0branch":
            flag = self.pop()
            if not flag:
                self.ip = cell[1]
        elif op == "do-setup":
            # ( limit start -- ) push to return stack: limit, index
            start = self.pop()
            limit = self.pop()
            self.rpush(limit)
            self.rpush(start)
        elif op == "loop-inc":
            # increment index; if not done, branch back
            idx = self.rpop()
            limit = self.rpop()
            idx += 1
            if idx < limit:
                self.rpush(limit)
                self.rpush(idx)
                self.ip = cell[1]
            # else fall through — loop done
        elif op == "plus-loop-inc":
            n = self.pop()
            idx = self.rpop()
            limit = self.rpop()
            idx += n
            # classic +LOOP exit when crossing limit boundary
            if n >= 0:
                cont = idx < limit
            else:
                cont = idx >= limit
            if cont:
                self.rpush(limit)
                self.rpush(idx)
                self.ip = cell[1]
        elif op == "leave":
            # drop loop params and branch out
            if len(self.rs) >= 2:
                self.rpop()
                self.rpop()
            self.ip = cell[1]
        elif op == "lit-string":
            self.push(cell[1])
        elif op == "does-run":
            # push PFA address then run does body
            self.push(cell[1])
            does_body = cell[2]
            # inline execute does body as temporary colon
            tw = Word(name="(does)", body=does_body)
            self.run_colon(tw)
        else:
            raise AshError(f"unknown special op: {op}")

    # -- compile helpers -----------------------------------------------------

    def compile_cell(self, cell: Any) -> None:
        if self.current is None:
            raise CompileError("compile outside definition")
        self.current.body.append(cell)

    def mark_fwd(self) -> int:
        """Leave a hole for a forward branch; return its index."""
        assert self.current is not None
        idx = len(self.current.body)
        self.current.body.append(None)  # placeholder
        return idx

    def resolve_fwd(self, idx: int, target: Optional[int] = None) -> None:
        assert self.current is not None
        if target is None:
            target = len(self.current.body)
        cell = self.current.body[idx]
        # cell is ("branch"|"0branch"|"leave", None) or None placeholder
        if cell is None:
            raise CompileError("resolve on empty hole")
        op = cell[0]
        self.current.body[idx] = (op, target)

    def here_code(self) -> int:
        assert self.current is not None
        return len(self.current.body)

    # -- file / include ------------------------------------------------------

    def include_file(self, path: str | Path) -> None:
        p = Path(path)
        if not p.is_file():
            # search next to this module and CWD
            candidates = [
                Path.cwd() / p,
                Path(__file__).resolve().parent / p,
                Path(__file__).resolve().parent / "lib" / p,
            ]
            for c in candidates:
                if c.is_file():
                    p = c
                    break
            else:
                raise AshError(f"file not found: {path}")
        text = p.read_text(encoding="utf-8")
        if text.startswith("\ufeff"):
            text = text[1:]
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if text.startswith("#!"):
            text = text.split("\n", 1)[1] if "\n" in text else ""
        saved = (self.input_buf, self.input_pos, self.line_no, self.source_name, self.state)
        try:
            self.interpret_line(text, source=str(p))
        finally:
            self.input_buf, self.input_pos, self.line_no, self.source_name, self.state = saved

    # -- core word installation ----------------------------------------------

    def _prim(self, name: str, fn: Callable[["Ash"], None], *, immediate: bool = False, doc: str = "") -> None:
        self.define(name, fn, immediate=immediate, doc=doc)

    def _install_core(self) -> None:
        V = self  # noqa: N806 — readability in closures

        # --- stack ---
        def _dup(vm: Ash) -> None:
            vm.push(vm.peek())
        def _drop(vm: Ash) -> None:
            vm.pop()
        def _swap(vm: Ash) -> None:
            a, b = vm.pop(), vm.pop()
            vm.push(a)
            vm.push(b)
        def _over(vm: Ash) -> None:
            vm.push(vm.peek(1))
        def _rot(vm: Ash) -> None:
            c, b, a = vm.pop(), vm.pop(), vm.pop()
            vm.push(b)
            vm.push(c)
            vm.push(a)
        def _nrot(vm: Ash) -> None:
            c, b, a = vm.pop(), vm.pop(), vm.pop()
            vm.push(c)
            vm.push(a)
            vm.push(b)
        def _tuck(vm: Ash) -> None:
            a, b = vm.pop(), vm.pop()
            vm.push(a)
            vm.push(b)
            vm.push(a)
        def _nip(vm: Ash) -> None:
            a, _b = vm.pop(), vm.pop()
            vm.push(a)
        def _two_dup(vm: Ash) -> None:
            a, b = vm.peek(), vm.peek(1)
            vm.push(b)
            vm.push(a)
        def _two_drop(vm: Ash) -> None:
            vm.pop()
            vm.pop()
        def _two_swap(vm: Ash) -> None:
            a, b, c, d = vm.pop(), vm.pop(), vm.pop(), vm.pop()
            vm.push(b)
            vm.push(a)
            vm.push(d)
            vm.push(c)
        def _qdup(vm: Ash) -> None:
            if vm.peek():
                vm.push(vm.peek())
        def _depth_w(vm: Ash) -> None:
            vm.push(vm.depth())
        def _pick(vm: Ash) -> None:
            n = int(vm.pop())
            vm.push(vm.peek(n))
        def _roll(vm: Ash) -> None:
            n = int(vm.pop())
            if n < 0 or n >= len(vm.ds):
                raise StackUnderflow("ROLL out of range")
            idx = len(vm.ds) - 1 - n
            val = vm.ds.pop(idx)
            vm.ds.append(val)

        self._prim("DUP", _dup, doc="( x -- x x )")
        self._prim("DROP", _drop, doc="( x -- )")
        self._prim("SWAP", _swap, doc="( a b -- b a )")
        self._prim("OVER", _over, doc="( a b -- a b a )")
        self._prim("ROT", _rot, doc="( a b c -- b c a )")
        self._prim("-ROT", _nrot, doc="( a b c -- c a b )")
        self._prim("TUCK", _tuck, doc="( a b -- b a b )")
        self._prim("NIP", _nip, doc="( a b -- b )")
        self._prim("2DUP", _two_dup, doc="( a b -- a b a b )")
        self._prim("2DROP", _two_drop, doc="( a b -- )")
        self._prim("2SWAP", _two_swap, doc="( a b c d -- c d a b )")
        self._prim("?DUP", _qdup, doc="( x -- x x | 0 ) dup if nonzero")
        self._prim("DEPTH", _depth_w, doc="( -- n )")
        self._prim("PICK", _pick, doc="( ... n -- ... xn )")
        self._prim("ROLL", _roll, doc="( ... n -- ... ) move nth to top")

        # return stack
        def _to_r(vm: Ash) -> None:
            vm.rpush(vm.pop())
        def _from_r(vm: Ash) -> None:
            vm.push(vm.rpop())
        def _r_fetch(vm: Ash) -> None:
            if not vm.rs:
                raise StackUnderflow("return stack underflow")
            vm.push(vm.rs[-1])
        self._prim(">R", _to_r, doc="( x -- ) (R: -- x )")
        self._prim("R>", _from_r, doc="( -- x ) (R: x -- )")
        self._prim("R@", _r_fetch, doc="( -- x ) (R: x -- x )")

        # --- arithmetic ---
        def _bin(op: Callable) -> Callable:
            def fn(vm: Ash) -> None:
                b, a = vm.pop(), vm.pop()
                vm.push(op(a, b))
            return fn

        self._prim("+", _bin(operator.add), doc="( a b -- a+b )")
        self._prim("-", _bin(operator.sub), doc="( a b -- a-b )")
        self._prim("*", _bin(operator.mul), doc="( a b -- a*b )")
        def _div(vm: Ash) -> None:
            b, a = vm.pop(), vm.pop()
            if b == 0:
                raise AshError("division by zero")
            if isinstance(a, int) and isinstance(b, int):
                vm.push(a // b)
            else:
                vm.push(a / b)
        def _mod(vm: Ash) -> None:
            b, a = vm.pop(), vm.pop()
            if b == 0:
                raise AshError("division by zero")
            vm.push(a % b)
        def _divmod(vm: Ash) -> None:
            b, a = vm.pop(), vm.pop()
            if b == 0:
                raise AshError("division by zero")
            q, r = divmod(a, b)
            vm.push(r)
            vm.push(q)
        def _negate(vm: Ash) -> None:
            vm.push(-vm.pop())
        def _abs(vm: Ash) -> None:
            vm.push(abs(vm.pop()))
        def _min(vm: Ash) -> None:
            vm.push(min(vm.pop(), vm.pop()))
        def _max(vm: Ash) -> None:
            vm.push(max(vm.pop(), vm.pop()))
        def _one_plus(vm: Ash) -> None:
            vm.push(vm.pop() + 1)
        def _one_minus(vm: Ash) -> None:
            vm.push(vm.pop() - 1)
        def _star_slash(vm: Ash) -> None:
            c, b, a = vm.pop(), vm.pop(), vm.pop()
            if c == 0:
                raise AshError("division by zero")
            vm.push((a * b) // c)
        def _lshift(vm: Ash) -> None:
            b, a = int(vm.pop()), int(vm.pop())
            vm.push(a << b)
        def _rshift(vm: Ash) -> None:
            b, a = int(vm.pop()), int(vm.pop())
            vm.push(a >> b)
        def _and(vm: Ash) -> None:
            vm.push(int(vm.pop()) & int(vm.pop()))
        def _or(vm: Ash) -> None:
            vm.push(int(vm.pop()) | int(vm.pop()))
        def _xor(vm: Ash) -> None:
            vm.push(int(vm.pop()) ^ int(vm.pop()))
        def _invert(vm: Ash) -> None:
            vm.push(~int(vm.pop()))

        self._prim("/", _div, doc="( a b -- a/b )")
        self._prim("MOD", _mod, doc="( a b -- a%b )")
        self._prim("/MOD", _divmod, doc="( a b -- r q )")
        self._prim("NEGATE", _negate, doc="( n -- -n )")
        self._prim("ABS", _abs, doc="( n -- |n| )")
        self._prim("MIN", _min, doc="( a b -- min )")
        self._prim("MAX", _max, doc="( a b -- max )")
        self._prim("1+", _one_plus, doc="( n -- n+1 )")
        self._prim("1-", _one_minus, doc="( n -- n-1 )")
        self._prim("*/", _star_slash, doc="( a b c -- (a*b)/c )")
        self._prim("LSHIFT", _lshift, doc="( x n -- x<<n )")
        self._prim("RSHIFT", _rshift, doc="( x n -- x>>n )")
        self._prim("AND", _and, doc="( a b -- a&b )")
        self._prim("OR", _or, doc="( a b -- a|b )")
        self._prim("XOR", _xor, doc="( a b -- a^b )")
        self._prim("INVERT", _invert, doc="( x -- ~x )")

        # comparisons — FORTH true is -1
        def _cmp(op: Callable) -> Callable:
            def fn(vm: Ash) -> None:
                b, a = vm.pop(), vm.pop()
                vm.push(-1 if op(a, b) else 0)
            return fn
        def _zero_eq(vm: Ash) -> None:
            vm.push(-1 if vm.pop() == 0 else 0)
        def _zero_lt(vm: Ash) -> None:
            vm.push(-1 if vm.pop() < 0 else 0)
        def _zero_gt(vm: Ash) -> None:
            vm.push(-1 if vm.pop() > 0 else 0)
        def _true(vm: Ash) -> None:
            vm.push(-1)
        def _false(vm: Ash) -> None:
            vm.push(0)

        self._prim("=", _cmp(operator.eq), doc="( a b -- flag )")
        self._prim("<>", _cmp(operator.ne), doc="( a b -- flag )")
        self._prim("<", _cmp(operator.lt), doc="( a b -- flag )")
        self._prim(">", _cmp(operator.gt), doc="( a b -- flag )")
        self._prim("<=", _cmp(operator.le), doc="( a b -- flag )")
        self._prim(">=", _cmp(operator.ge), doc="( a b -- flag )")
        self._prim("0=", _zero_eq, doc="( n -- flag )")
        self._prim("0<", _zero_lt, doc="( n -- flag )")
        self._prim("0>", _zero_gt, doc="( n -- flag )")
        self._prim("TRUE", _true, doc="( -- -1 )")
        self._prim("FALSE", _false, doc="( -- 0 )")

        # --- I/O ---
        def _dot(vm: Ash) -> None:
            n = vm.pop()
            if isinstance(n, int) and vm.base != 10:
                print(_format_base(n, vm.base), end=" ")
            else:
                print(n, end=" ")
        def _dot_s(vm: Ash) -> None:
            items = " ".join(_format_val(x, vm.base) for x in vm.ds)
            print(f"<{len(vm.ds)}> {items}", end=" " if items else "")
            print()
        def _cr(vm: Ash) -> None:
            print()
        def _space(vm: Ash) -> None:
            print(" ", end="")
        def _spaces(vm: Ash) -> None:
            n = int(vm.pop())
            print(" " * max(0, n), end="")
        def _emit(vm: Ash) -> None:
            print(chr(int(vm.pop()) & 0x10FFFF), end="")
        def _key(vm: Ash) -> None:
            ch = sys.stdin.read(1)
            vm.push(ord(ch) if ch else 0)
        def _type(vm: Ash) -> None:
            s = vm.pop()
            print(str(s), end="")
        def _skip_one_blank(vm: Ash) -> None:
            # ANS: the blank that ends the word name is already consumed by word();
            # one optional leading space before the parsed text is conventional.
            if vm.input_pos < len(vm.input_buf) and vm.input_buf[vm.input_pos] == " ":
                vm.input_pos += 1

        def _dot_quote_imm(vm: Ash) -> None:
            _skip_one_blank(vm)
            s = vm.parse_until('"', required=True, what='." string')
            if vm.state == "compile":
                vm.compile_cell(("lit-string", s or ""))
                vm.compile_cell(vm.dict["TYPE"])
            else:
                print(s or "", end="")

        def _s_quote_imm(vm: Ash) -> None:
            _skip_one_blank(vm)
            s = vm.parse_until('"', required=True, what='S" string')
            if vm.state == "compile":
                vm.compile_cell(("lit-string", s or ""))
            else:
                vm.push(s or "")

        def _paren_imm(vm: Ash) -> None:
            # ( comment )  — ANS FORTH. Space after ( required (word boundary).
            # May span lines. Closing ) is required.
            vm.parse_until(")", required=True, what="( comment )")

        def _backslash_imm(vm: Ash) -> None:
            # \ comment  — rest of line (ANS CORE EXT)
            vm.skip_line()

        self._prim(".", _dot, doc="( n -- ) print top")
        self._prim(".S", _dot_s, doc="( -- ) print stack")
        self._prim("CR", _cr, doc="( -- ) newline")
        self._prim("SPACE", _space, doc="( -- )")
        self._prim("SPACES", _spaces, doc="( n -- )")
        self._prim("EMIT", _emit, doc="( c -- )")
        self._prim("KEY", _key, doc="( -- c )")
        self._prim("TYPE", _type, doc="( s -- ) print string")
        self._prim('."', _dot_quote_imm, immediate=True, doc='( -- ) parse and print until "')
        self._prim('S"', _s_quote_imm, immediate=True, doc='( -- s ) parse string until "')
        self._prim("(", _paren_imm, immediate=True, doc="( -- ) comment until )")
        self._prim("\\", _backslash_imm, immediate=True, doc="( -- ) line comment")

        # --- defining words ---
        def _colon(vm: Ash) -> None:
            name = vm.word()
            if not name:
                raise CompileError(": needs a name")
            w = vm.define(name, [], doc="")
            w.smudge = True
            vm.current = w
            vm.state = "compile"
            vm._control = []
            w.source = name
        def _semicolon(vm: Ash) -> None:
            if vm.state != "compile" or vm.current is None:
                raise CompileError("; without :")
            if vm._control:
                raise CompileError(f"unclosed control structure: {vm._control[-1][0]}")
            vm.current.smudge = False
            vm.current.source = vm.current.name
            vm.current = None
            vm.state = "interpret"
        def _immediate(vm: Ash) -> None:
            w = vm.latest()
            if w is None:
                raise AshError("IMMEDIATE with no latest word")
            w.immediate = True
        def _constant(vm: Ash) -> None:
            name = vm.word()
            if not name:
                raise CompileError("CONSTANT needs a name")
            val = vm.pop()
            def body(v: Ash, _val=val) -> None:
                v.push(_val)
            vm.define(name, body, doc=f"( -- {val} )")
        def _variable(vm: Ash) -> None:
            name = vm.word()
            if not name:
                raise CompileError("VARIABLE needs a name")
            addr = vm.allot(1)
            def body(v: Ash, _addr=addr) -> None:
                v.push(_addr)
            vm.define(name, body, doc=f"( -- addr )")
        def _create(vm: Ash) -> None:
            name = vm.word()
            if not name:
                raise CompileError("CREATE needs a name")
            addr = vm.allot(0)  # here, no cells yet
            def body(v: Ash, _addr=addr) -> None:
                v.push(_addr)
            vm.define(name, body, doc="( -- addr )")
        def _allot(vm: Ash) -> None:
            n = int(vm.pop())
            vm.allot(n)
        def _comma(vm: Ash) -> None:
            val = vm.pop()
            addr = vm.allot(1)
            vm._here_mem[addr] = val
        def _fetch(vm: Ash) -> None:
            addr = int(vm.pop())
            if addr not in vm._here_mem:
                raise AshError(f"invalid address {addr}")
            vm.push(vm._here_mem[addr])
        def _store(vm: Ash) -> None:
            addr = int(vm.pop())
            val = vm.pop()
            vm._here_mem[addr] = val
        def _plus_store(vm: Ash) -> None:
            addr = int(vm.pop())
            val = vm.pop()
            vm._here_mem[addr] = vm._here_mem.get(addr, 0) + val
        def _here(vm: Ash) -> None:
            vm.push(vm._here)
        def _cells(vm: Ash) -> None:
            vm.push(int(vm.pop()) * 1)
        def _cell_plus(vm: Ash) -> None:
            vm.push(int(vm.pop()) + 1)
        def _tick(vm: Ash) -> None:
            name = vm.word()
            if not name:
                raise AshError("' needs a name")
            w = vm.find(name)
            if w is None:
                raise UndefinedWord(f"undefined word: {name}", word=name)
            if vm.state == "compile":
                vm.compile_cell(("lit", w))
            else:
                vm.push(w)
        def _execute_w(vm: Ash) -> None:
            w = vm.pop()
            if not isinstance(w, Word):
                raise AshError("EXECUTE needs a word")
            vm.execute(w)
        def _see(vm: Ash) -> None:
            name = vm.word()
            if not name:
                raise AshError("SEE needs a name")
            w = vm.find(name)
            if w is None:
                raise UndefinedWord(f"undefined word: {name}", word=name)
            _print_see(w)
        def _forget(vm: Ash) -> None:
            name = vm.word()
            if not name:
                raise AshError("FORGET needs a name")
            key = name.upper()
            if key not in vm.dict:
                raise UndefinedWord(f"undefined word: {name}", word=name)
            # forget this and everything defined after
            if key in vm.order:
                idx = vm.order.index(key)
                doomed = vm.order[idx:]
                vm.order = vm.order[:idx]
                for d in doomed:
                    vm.dict.pop(d, None)
            else:
                vm.dict.pop(key, None)

        self._prim(":", _colon, doc="( -- ) start colon definition")
        self._prim(";", _semicolon, immediate=True, doc="( -- ) end colon definition")
        self._prim("IMMEDIATE", _immediate, doc="( -- ) mark latest immediate")
        self._prim("CONSTANT", _constant, doc="( n -- ) name a constant")
        self._prim("VARIABLE", _variable, doc="( -- ) name a variable")
        self._prim("CREATE", _create, doc="( -- ) create word returning here")
        self._prim("ALLOT", _allot, doc="( n -- ) allocate n cells")
        self._prim(",", _comma, doc="( n -- ) allot and store")
        self._prim("@", _fetch, doc="( addr -- n )")
        self._prim("!", _store, doc="( n addr -- )")
        self._prim("+!", _plus_store, doc="( n addr -- )")
        self._prim("HERE", _here, doc="( -- addr )")
        self._prim("CELLS", _cells, doc="( n -- n )")
        self._prim("CELL+", _cell_plus, doc="( addr -- addr+1 )")
        self._prim("'", _tick, immediate=True, doc="( -- xt )")
        self._prim("EXECUTE", _execute_w, doc="( xt -- )")
        self._prim("SEE", _see, doc="( -- ) decompile next word")
        self._prim("FORGET", _forget, doc="( -- ) forget word and newer")

        # VALUE / TO — modern convenience
        def _value(vm: Ash) -> None:
            name = vm.word()
            if not name:
                raise CompileError("VALUE needs a name")
            val = vm.pop()
            addr = vm.allot(1)
            vm._here_mem[addr] = val
            def body(v: Ash, _addr=addr) -> None:
                v.push(v._here_mem[_addr])
            w = vm.define(name, body, doc="( -- n )")
            w._value_addr = addr  # type: ignore[attr-defined]
        def _to(vm: Ash) -> None:
            name = vm.word()
            if not name:
                raise AshError("TO needs a name")
            w = vm.find(name)
            if w is None or not hasattr(w, "_value_addr"):
                raise AshError(f"{name} is not a VALUE")
            addr = w._value_addr  # type: ignore[attr-defined]
            if vm.state == "compile":
                vm.compile_cell(("lit", addr))
                vm.compile_cell(vm.dict["!"])
            else:
                vm._here_mem[addr] = vm.pop()
        self._prim("VALUE", _value, doc="( n -- ) named value")
        self._prim("TO", _to, immediate=True, doc="( n -- ) set VALUE")

        # --- control flow (immediate) ---
        def _if(vm: Ash) -> None:
            if vm.state != "compile":
                raise CompileError("IF only while compiling")
            vm.compile_cell(("0branch", None))
            hole = len(vm.current.body) - 1  # type: ignore[union-attr]
            vm._control.append(("if", hole))
        def _else(vm: Ash) -> None:
            if not vm._control or vm._control[-1][0] != "if":
                raise CompileError("ELSE without IF")
            _, if_hole = vm._control.pop()
            vm.compile_cell(("branch", None))
            else_hole = len(vm.current.body) - 1  # type: ignore[union-attr]
            vm.resolve_fwd(if_hole)
            vm._control.append(("else", else_hole))
        def _then(vm: Ash) -> None:
            if not vm._control or vm._control[-1][0] not in ("if", "else"):
                raise CompileError("THEN without IF")
            _, hole = vm._control.pop()
            vm.resolve_fwd(hole)
        def _begin(vm: Ash) -> None:
            if vm.state != "compile":
                raise CompileError("BEGIN only while compiling")
            vm._control.append(("begin", vm.here_code()))
        def _again(vm: Ash) -> None:
            if not vm._control or vm._control[-1][0] != "begin":
                raise CompileError("AGAIN without BEGIN")
            _, dest = vm._control.pop()
            vm.compile_cell(("branch", dest))
        def _until(vm: Ash) -> None:
            if not vm._control or vm._control[-1][0] != "begin":
                raise CompileError("UNTIL without BEGIN")
            _, dest = vm._control.pop()
            vm.compile_cell(("0branch", dest))
        def _while(vm: Ash) -> None:
            if not vm._control or vm._control[-1][0] != "begin":
                raise CompileError("WHILE without BEGIN")
            vm.compile_cell(("0branch", None))
            hole = len(vm.current.body) - 1  # type: ignore[union-attr]
            vm._control.append(("while", hole))
        def _repeat(vm: Ash) -> None:
            if len(vm._control) < 2:
                raise CompileError("REPEAT without BEGIN/WHILE")
            kind_w, while_hole = vm._control.pop()
            kind_b, begin_dest = vm._control.pop()
            if kind_w != "while" or kind_b != "begin":
                raise CompileError("REPEAT without BEGIN/WHILE")
            vm.compile_cell(("branch", begin_dest))
            vm.resolve_fwd(while_hole)
        def _do(vm: Ash) -> None:
            if vm.state != "compile":
                raise CompileError("DO only while compiling")
            vm.compile_cell(("do-setup",))
            vm._control.append(("do", vm.here_code()))
        def _loop(vm: Ash) -> None:
            if not vm._control or vm._control[-1][0] not in ("do", "leave"):
                # allow leave markers under do
                pass
            # pop leave holes then do
            leaves = []
            while vm._control and vm._control[-1][0] == "leave":
                leaves.append(vm._control.pop()[1])
            if not vm._control or vm._control[-1][0] != "do":
                raise CompileError("LOOP without DO")
            _, dest = vm._control.pop()
            vm.compile_cell(("loop-inc", dest))
            end = vm.here_code()
            for h in leaves:
                vm.resolve_fwd(h, end)
        def _plus_loop(vm: Ash) -> None:
            leaves = []
            while vm._control and vm._control[-1][0] == "leave":
                leaves.append(vm._control.pop()[1])
            if not vm._control or vm._control[-1][0] != "do":
                raise CompileError("+LOOP without DO")
            _, dest = vm._control.pop()
            vm.compile_cell(("plus-loop-inc", dest))
            end = vm.here_code()
            for h in leaves:
                vm.resolve_fwd(h, end)
        def _leave(vm: Ash) -> None:
            if vm.state != "compile":
                raise CompileError("LEAVE only while compiling")
            vm.compile_cell(("leave", None))
            hole = len(vm.current.body) - 1  # type: ignore[union-attr]
            vm._control.append(("leave", hole))
        def _i(vm: Ash) -> None:
            if len(vm.rs) < 1:
                raise StackUnderflow("I outside DO loop")
            vm.push(vm.rs[-1])
        def _j(vm: Ash) -> None:
            if len(vm.rs) < 3:
                raise StackUnderflow("J outside nested DO loop")
            vm.push(vm.rs[-3])
        def _unloop(vm: Ash) -> None:
            if len(vm.rs) >= 2:
                vm.rpop()
                vm.rpop()
        def _exit(vm: Ash) -> None:
            # force colon to end by jumping past end
            # trick: set ip huge; run_colon loop exits
            vm.ip = 10**9
        def _recurse(vm: Ash) -> None:
            if vm.current is None:
                raise CompileError("RECURSE outside definition")
            # compile call to word being defined (even if smudged)
            vm.compile_cell(vm.current)

        self._prim("IF", _if, immediate=True, doc="( flag -- )")
        self._prim("ELSE", _else, immediate=True, doc="( -- )")
        self._prim("THEN", _then, immediate=True, doc="( -- )")
        self._prim("BEGIN", _begin, immediate=True, doc="( -- )")
        self._prim("AGAIN", _again, immediate=True, doc="( -- )")
        self._prim("UNTIL", _until, immediate=True, doc="( flag -- )")
        self._prim("WHILE", _while, immediate=True, doc="( flag -- )")
        self._prim("REPEAT", _repeat, immediate=True, doc="( -- )")
        self._prim("DO", _do, immediate=True, doc="( limit start -- )")
        self._prim("LOOP", _loop, immediate=True, doc="( -- )")
        self._prim("+LOOP", _plus_loop, immediate=True, doc="( n -- )")
        self._prim("LEAVE", _leave, immediate=True, doc="( -- ) exit DO")
        self._prim("I", _i, doc="( -- i ) loop index")
        self._prim("J", _j, doc="( -- j ) outer loop index")
        self._prim("UNLOOP", _unloop, doc="( -- ) drop loop params")
        self._prim("EXIT", _exit, doc="( -- ) return from word")
        self._prim("RECURSE", _recurse, immediate=True, doc="( -- ) call self")

        # --- system ---
        def _words(vm: Ash) -> None:
            names = [n for n in vm.order if n in vm.dict and not vm.dict[n].smudge]
            width = 0
            cols = 8
            col_w = 12
            for i, n in enumerate(names):
                print(f"{n:<{col_w}}", end="")
                if (i + 1) % cols == 0:
                    print()
            if len(names) % cols:
                print()
            print(f"({len(names)} words)")
        def _help(vm: Ash) -> None:
            print("""\
Ash map — Forth-2012 subset (not a paid-standard claim)
  CORE       stacks math compare : ; IF DO @ ! CREATE S" ."
  CORE-EXT   VALUE TO DEFER IS CASE MARKER [] POSTPONE
  EXCEPTION  CATCH THROW ABORT ABORT"
  FILE       OPEN-FILE READ-LINE INCLUDED REQUIRE R/O W/O
  FLOATING   F+ F- F* F/ F. S>F F>S FSQRT  (own stack; 1.5e2)
  DOUBLE     D+ D- D. 2@ 2! 2CONSTANT
  STRING     COMPARE /STRING SEARCH -TRAILING
  MEMORY     ALLOCATE FREE RESIZE MOVE FILL
  FACILITY   MS PAGE TIME&DATE AT-XY
  TOOLS      WORDS SEE .S DUMP ? BYE
  HOST       ARGC ARGV EXIT-CODE GETENV SYSTEM
  query      WORDSETS   S" FILE" ENVIRONMENT?
Principles
  1. stack is the whiteboard — values flow through it
  2. dictionary is the language — : square DUP * ; grows it
""")
        def _bye(vm: Ash) -> None:
            vm.quit_flag = True
            raise SystemExit(vm.exit_code)
        def _include(vm: Ash) -> None:
            name = vm.word()
            if not name:
                raise AshError("INCLUDE needs a path")
            # strip quotes if present
            if name.startswith('"') and name.endswith('"'):
                name = name[1:-1]
            vm.include_file(name)
        def _load(vm: Ash) -> None:
            path = str(vm.pop())
            vm.include_file(path)
        def _shell(vm: Ash) -> None:
            cmd = str(vm.pop())
            code = os.system(cmd)
            vm.push(code)
        def _base_w(vm: Ash) -> None:
            # expose BASE as a pseudo-variable address -1
            vm.push(-1)
        # intercept @ ! for BASE
        real_fetch = self.dict["@"].body
        real_store = self.dict["!"].body
        def _fetch_base(vm: Ash) -> None:
            addr = vm.peek()
            if addr == -1:
                vm.pop()
                vm.push(vm.base)
            else:
                real_fetch(vm)
        def _store_base(vm: Ash) -> None:
            addr = vm.peek()
            if addr == -1:
                vm.pop()
                vm.base = int(vm.pop())
            else:
                real_store(vm)
        self.dict["@"].body = _fetch_base
        self.dict["!"].body = _store_base

        def _hex(vm: Ash) -> None:
            vm.base = 16
        def _decimal(vm: Ash) -> None:
            vm.base = 10
        def _binary(vm: Ash) -> None:
            vm.base = 2

        self._prim("WORDS", _words, doc="( -- ) list dictionary")
        self._prim("HELP", _help, doc="( -- ) short map")
        self._prim("BYE", _bye, doc="( -- ) leave Ash")
        self._prim("INCLUDE", _include, doc="( -- ) load file named next")
        self._prim("LOAD", _load, doc="( path -- ) load file")
        self._prim("SHELL", _shell, doc="( cmd -- code ) run host shell")
        self._prim("BASE", _base_w, doc="( -- addr ) number base")
        self._prim("HEX", _hex, doc="( -- ) BASE=16")
        self._prim("DECIMAL", _decimal, doc="( -- ) BASE=10")
        self._prim("BINARY", _binary, doc="( -- ) BASE=2")

        def _version(vm: Ash) -> None:
            vm.push(VERSION)
        def _clear(vm: Ash) -> None:
            vm.ds.clear()
        def _abort(vm: Ash) -> None:
            vm.ds.clear()
            vm.rs.clear()
            raise AshError("ABORT")
        def _quit(vm: Ash) -> None:
            vm.rs.clear()
            vm.state = "interpret"
            vm.current = None
            vm._control = []
            vm.quit_flag = True

        self._prim("VERSION", _version, doc="( -- s )")
        self._prim("CLEAR", _clear, doc="( ... -- ) empty data stack")
        self._prim("ABORT", _abort, doc="( -- ) clear stacks and error")
        self._prim("QUIT", _quit, doc="( -- ) reset interpreter")

        # logical sugar used by prelude
        def _invert_flag(vm: Ash) -> None:
            vm.push(0 if vm.pop() else -1)
        self._prim("NOT", _invert_flag, doc="( flag -- flag ) logical not")
        self.wordsets_present.add("CORE")
        self.wordsets_present.add("TOOLS")


def _format_base(n: int, base: int) -> str:
    if n < 0:
        return "-" + _format_base(-n, base)
    if base == 16:
        return hex(n)[2:].upper()
    if base == 2:
        return bin(n)[2:]
    if base == 8:
        return oct(n)[2:]
    alphabet = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    if not (2 <= base <= 36):
        return str(n)
    if n == 0:
        return "0"
    digits = []
    while n:
        n, d = divmod(n, base)
        digits.append(alphabet[d])
    return "".join(reversed(digits))


def _format_val(x: Any, base: int) -> str:
    if isinstance(x, int):
        return _format_base(x, base) if base != 10 else str(x)
    if isinstance(x, Word):
        return f"'{x.name}"
    if isinstance(x, str):
        return repr(x)
    return str(x)


def _print_see(w: Word) -> None:
    if callable(w.body):
        print(f"{w.name} (primitive){' IMMEDIATE' if w.immediate else ''}")
        if w.doc:
            print(f"  {w.doc}")
        return
    if not isinstance(w.body, list):
        print(f"{w.name} (unknown)")
        return
    parts = [":", w.name]
    for cell in w.body:
        if isinstance(cell, Word):
            parts.append(cell.name)
        elif isinstance(cell, tuple):
            op = cell[0]
            if op == "lit":
                parts.append(str(cell[1]) if not isinstance(cell[1], Word) else f"'{cell[1].name}")
            elif op == "lit-string":
                parts.append(f'S"{cell[1]}"')
            elif op == "branch":
                parts.append(f"(branch->{cell[1]})")
            elif op == "0branch":
                parts.append(f"(0branch->{cell[1]})")
            elif op == "do-setup":
                parts.append("DO")
            elif op == "loop-inc":
                parts.append(f"(loop->{cell[1]})")
            elif op == "plus-loop-inc":
                parts.append(f"(+loop->{cell[1]})")
            elif op == "leave":
                parts.append(f"(leave->{cell[1]})")
            else:
                parts.append(str(cell))
        else:
            parts.append(str(cell))
    parts.append(";")
    if w.immediate:
        parts.append("IMMEDIATE")
    print(" ".join(parts))
    if w.doc:
        print(f"  {w.doc}")


# ---------------------------------------------------------------------------
# REPL
# ---------------------------------------------------------------------------

def repl(vm: Optional[Ash] = None, *, quiet: bool = False) -> int:
    vm = vm or Ash()
    if not quiet:
        print(BANNER, end="")
    # load prelude if present
    prelude = Path(__file__).resolve().parent / "lib" / "prelude.ash"
    if prelude.is_file():
        try:
            vm.include_file(prelude)
        except Exception as e:
            print(f"prelude: {e}", file=sys.stderr)

    while True:
        try:
            if vm.state == "compile":
                prompt = "ash] "
            else:
                prompt = "ash> "
            try:
                line = input(prompt)
            except EOFError:
                print()
                break
            if not line.strip():
                continue
            vm.interpret_line(line, source="<repl>")
            if vm.state == "interpret" and not quiet:
                print(" ok")
        except SystemExit:
            break
        except AshError as e:
            print(f" error: {e}")
            _show_stack(vm)
            vm.state = "interpret"
            vm.current = None
            vm._control = []
            vm.rs.clear()
        except Exception as e:
            print(f" host-error: {e}")
            if os.environ.get("ASH_DEBUG"):
                traceback.print_exc()
            vm.state = "interpret"
            vm.current = None
            vm._control = []
            vm.rs.clear()
    return 0


def _show_stack(vm: Ash) -> None:
    items = " ".join(_format_val(x, vm.base) for x in vm.ds)
    print(f"  stack: <{len(vm.ds)}> {items}")


def run_file(path: str, *, args: Optional[List[str]] = None) -> int:
    args = list(args or [])
    vm = Ash(argv=args)
    prelude = Path(__file__).resolve().parent / "lib" / "prelude.ash"
    if prelude.is_file():
        vm.include_file(prelude)
    try:
        vm.include_file(path)
        return vm.exit_code
    except SystemExit as e:
        return int(e.code) if isinstance(e.code, int) else vm.exit_code
    except AshError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        return repl()
    if argv[0] in ("-h", "--help"):
        print("usage: ash [file.ash] [args...]")
        print("       ash -c 'words...'")
        print("       ash              # REPL")
        print("wordsets: CORE CORE-EXT EXCEPTION FILE FLOATING DOUBLE STRING")
        print("          MEMORY FACILITY TOOLS TOOLS-EXT HOST")
        return 0
    if argv[0] in ("-v", "--version"):
        print(f"Ash {VERSION}")
        return 0
    if argv[0] == "-c":
        code = " ".join(argv[1:])
        vm = Ash(argv=[])
        prelude = Path(__file__).resolve().parent / "lib" / "prelude.ash"
        if prelude.is_file():
            vm.include_file(prelude)
        try:
            vm.interpret_line(code, source="-c")
            return vm.exit_code
        except SystemExit as e:
            return int(e.code) if isinstance(e.code, int) else vm.exit_code
        except AshError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
    return run_file(argv[0], args=argv[1:])


if __name__ == "__main__":
    # Ensure `import ash` and `python3 ash.py` share one module identity
    # (wordsets and tests import ash.Word / ash.Ash).
    if sys.modules.get("ash") is not sys.modules.get("__main__"):
        sys.modules.setdefault("ash", sys.modules["__main__"])
    sys.exit(main())
