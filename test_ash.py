#!/usr/bin/env python3
"""Tests for Ash — resurrected FORTH."""

from __future__ import annotations

import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ash import Ash, AshError, StackUnderflow, UndefinedWord, run_file


def run(code: str, vm: Ash | None = None) -> Ash:
    vm = vm or Ash()
    prelude = Path(__file__).resolve().parent / "lib" / "prelude.ash"
    if prelude.is_file() and "FACT" not in vm.dict:
        vm.include_file(prelude)
    vm.interpret_line(code)
    return vm


def stack_of(code: str) -> list:
    return run(code).ds[:]


class TestStack(unittest.TestCase):
    def test_push_numbers(self):
        self.assertEqual(stack_of("1 2 3"), [1, 2, 3])

    def test_dup_drop_swap(self):
        self.assertEqual(stack_of("5 DUP"), [5, 5])
        self.assertEqual(stack_of("1 2 DROP"), [1])
        self.assertEqual(stack_of("1 2 SWAP"), [2, 1])
        self.assertEqual(stack_of("1 2 OVER"), [1, 2, 1])
        self.assertEqual(stack_of("1 2 3 ROT"), [2, 3, 1])

    def test_underflow(self):
        with self.assertRaises(StackUnderflow):
            run("DROP")


class TestMath(unittest.TestCase):
    def test_arith(self):
        self.assertEqual(stack_of("3 4 +"), [7])
        self.assertEqual(stack_of("10 3 -"), [7])
        self.assertEqual(stack_of("6 7 *"), [42])
        self.assertEqual(stack_of("20 4 /"), [5])
        self.assertEqual(stack_of("20 6 MOD"), [2])
        self.assertEqual(stack_of("20 6 /MOD"), [2, 3])

    def test_compare(self):
        self.assertEqual(stack_of("3 3 ="), [-1])
        self.assertEqual(stack_of("3 4 ="), [0])
        self.assertEqual(stack_of("0 0="), [-1])
        self.assertEqual(stack_of("5 0="), [0])


class TestColon(unittest.TestCase):
    def test_define_and_run(self):
        vm = run(": SQUARE DUP * ; 5 SQUARE")
        self.assertEqual(vm.ds, [25])

    def test_if_else(self):
        vm = run(": T DUP 0= IF DROP 99 ELSE 1+ THEN ; 0 T 5 T")
        self.assertEqual(vm.ds, [99, 6])

    def test_begin_until(self):
        # count down to 0
        vm = run(": CD BEGIN DUP . 1- DUP 0= UNTIL DROP ;")
        buf = io.StringIO()
        with redirect_stdout(buf):
            vm.interpret_line("3 CD")
        self.assertIn("3", buf.getvalue())
        self.assertEqual(vm.ds, [])

    def test_do_loop(self):
        vm = run(": SUM 0 SWAP 1+ 1 DO I + LOOP ; 5 SUM")
        self.assertEqual(vm.ds, [15])

    def test_factorial_recurse(self):
        self.assertEqual(stack_of("6 FACT"), [720])

    def test_fib(self):
        self.assertEqual(stack_of("10 FIB"), [55])


class TestMemory(unittest.TestCase):
    def test_variable(self):
        vm = run("VARIABLE X  42 X !  X @")
        self.assertEqual(vm.ds, [42])

    def test_constant(self):
        vm = run("7 CONSTANT SEVEN  SEVEN SEVEN +")
        self.assertEqual(vm.ds, [14])

    def test_value_to(self):
        vm = run("10 VALUE N  N  3 TO N  N")
        self.assertEqual(vm.ds, [10, 3])


class TestStrings(unittest.TestCase):
    def test_s_quote(self):
        vm = run('S" hello"')
        self.assertEqual(vm.ds, ["hello"])

    def test_dot_quote(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            run('." hi"')
        self.assertIn("hi", buf.getvalue())


class TestComments(unittest.TestCase):
    def test_paren_comment(self):
        self.assertEqual(stack_of("1 ( ignored text ) 2 +"), [3])

    def test_paren_stack_picture(self):
        vm = run(": INC ( n -- n+1 ) 1+ ; 10 INC")
        self.assertEqual(vm.ds, [11])

    def test_paren_multiline(self):
        self.assertEqual(stack_of("1 ( line1\n line2 ) 2 +"), [3])

    def test_backslash_comment(self):
        self.assertEqual(stack_of("1 2 + \\ this is ignored\n"), [3])

    def test_backslash_mid_line(self):
        self.assertEqual(stack_of("3 4 + \\ sum\n 10 +"), [17])

    def test_hash_comment(self):
        self.assertEqual(stack_of("1 2 + # ignored\n"), [3])

    def test_unclosed_paren(self):
        with self.assertRaises(AshError):
            run("( unclosed comment")

    def test_comment_inside_colon(self):
        vm = run(": F ( a b -- c ) + ; 3 4 F")
        self.assertEqual(vm.ds, [7])


class TestControlErrors(unittest.TestCase):
    def test_undefined(self):
        with self.assertRaises(UndefinedWord):
            run("NO-SUCH-WORD")

    def test_semicolon_outside(self):
        with self.assertRaises(AshError):
            run(";")


class TestBases(unittest.TestCase):
    def test_hex_literal(self):
        self.assertEqual(stack_of("0xFF"), [255])
        self.assertEqual(stack_of("0b1010"), [10])
        self.assertEqual(stack_of("16#FF"), [255])


class TestPrelude(unittest.TestCase):
    def test_gcd(self):
        self.assertEqual(stack_of("48 18 GCD"), [6])

    def test_sum_to(self):
        self.assertEqual(stack_of("100 SUM-TO"), [5050])

    def test_square_cube(self):
        self.assertEqual(stack_of("4 SQUARE"), [16])
        self.assertEqual(stack_of("3 CUBE"), [27])


class TestDemo(unittest.TestCase):
    def test_demo_runs(self):
        demo = Path(__file__).resolve().parent / "examples" / "demo.ash"
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = run_file(str(demo))
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("120", out)   # 5 FACT
        self.assertIn("55", out)    # 10 FIB
        self.assertIn("5050", out)  # 100 SUM-TO


class TestWordsets(unittest.TestCase):
    def test_wordsets_present(self):
        vm = Ash()
        for ws in ("CORE", "FILE", "FLOATING", "EXCEPTION", "HOST", "TOOLS"):
            self.assertIn(ws, vm.wordsets_present)

    def test_environment_query(self):
        vm = run('S" FLOATING" ENVIRONMENT?')
        self.assertEqual(vm.ds[-1], -1)
        self.assertEqual(vm.ds[-2], -1)

    def test_float_stack(self):
        vm = run("2 S>F 3 S>F F* F>S")
        self.assertEqual(vm.ds[-1], 6)
        vm2 = run("1.5e1 F>S")
        self.assertEqual(vm2.ds[-1], 15)

    def test_catch_throw(self):
        vm = run(": BOOM 7 THROW ; ' BOOM CATCH")
        self.assertEqual(vm.ds[-1], 7)

    def test_catch_ok(self):
        vm = run(": FINE 3 ; ' FINE CATCH")
        self.assertEqual(vm.ds[-2:], [3, 0])

    def test_file_roundtrip(self):
        path = "/tmp/ash-test-ws.txt"
        vm = Ash()
        prelude = Path(__file__).resolve().parent / "lib" / "prelude.ash"
        if prelude.is_file():
            vm.include_file(prelude)
        # CREATE-FILE ( path fam -- fileid ior )
        vm.interpret_line(f'S" {path}" W/O CREATE-FILE THROW')
        # stack: fileid
        vm.interpret_line('DUP S" hi-ash" ROT WRITE-LINE THROW')
        vm.interpret_line("CLOSE-FILE THROW")
        vm.interpret_line(f'S" {path}" R/O OPEN-FILE THROW')
        # stack: fileid
        vm.interpret_line("DUP READ-LINE THROW DROP")
        # stack: fileid str
        self.assertEqual(vm.ds[-1], "hi-ash")
        vm.interpret_line("DROP CLOSE-FILE THROW")

    def test_argv(self):
        vm = Ash(argv=["foo", "bar"])
        vm.interpret_line("ARGC")
        self.assertEqual(vm.ds[-1], 2)
        vm.interpret_line("0 ARGV")
        self.assertEqual(vm.ds[-1], "foo")

    def test_exit_code(self):
        with self.assertRaises(SystemExit) as cm:
            run("3 EXIT-CODE")
        self.assertEqual(cm.exception.code, 3)

    def test_case(self):
        # default: leave 0 under selector for ENDCASE DROP → 0
        vm = run(": T CASE 1 OF 10 ENDOF 2 OF 20 ENDOF 0 SWAP ENDCASE ; 1 T 2 T 3 T")
        self.assertEqual(vm.ds, [10, 20, 0])

    def test_compare(self):
        self.assertEqual(stack_of('S" a" S" a" COMPARE'), [0])
        self.assertEqual(stack_of('S" a" S" b" COMPARE'), [-1])

    def test_defer_is(self):
        vm = run("DEFER OP  : INC 1+ ; ' INC IS OP  5 OP")
        self.assertEqual(vm.ds, [6])


if __name__ == "__main__":
    unittest.main()
