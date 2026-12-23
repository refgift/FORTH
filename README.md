# Ash — a resurrected FORTH

FORTH is about 56 years old. Ash keeps the soul and rebuilds the body.

**Ash 0.2** is a *Forth-2012-oriented subset*: the two classic principles, plus optional **wordsets** in the spirit of the ANSI/ISO documents (those PDFs cost money; the wordset *map* is public knowledge).

> Not a paid conformance claim. A practical resurrection you can read and extend.

## Two principles

1. **The stack is the whiteboard.** Values live there; words rearrange them.
2. **The dictionary is the language.** `: name ... ;` grows the language under your feet.

## Quick start

```bash
./ash                         # REPL
./ash examples/demo.ash
./ash examples/wordsets.ash
./ash -c 'WORDSETS'
./ash app.ash arg1 arg2       # ARGC / ARGV inside
python3 test_ash.py
```

## Wordsets (Forth-2012 style)

| Wordset | Role | Examples |
|---------|------|----------|
| **CORE** | stacks, arith, `: ;` control, memory, I/O | `DUP + IF @ S"` |
| **CORE-EXT** | modern CORE | `VALUE TO DEFER IS CASE MARKER POSTPONE` |
| **EXCEPTION** | non-local exit | `CATCH THROW ABORT ABORT"` |
| **FILE** | host files | `OPEN-FILE READ-LINE INCLUDED REQUIRE R/O` |
| **FLOATING** | separate FP stack | `F+ F. S>F 1.5e2 FSQRT` |
| **DOUBLE** | double-cell-ish | `D+ D. 2@ 2! 2CONSTANT` |
| **STRING** | string ops | `COMPARE /STRING SEARCH` |
| **MEMORY** | heap | `ALLOCATE FREE RESIZE MOVE FILL` |
| **FACILITY** | console/time | `MS PAGE TIME&DATE AT-XY` |
| **TOOLS** | inspect | `WORDS SEE .S DUMP ? BYE` |
| **TOOLS-EXT** | meta | `WORDSETS [IF] [DEFINED]` |
| **HOST** | process | `ARGC ARGV EXIT-CODE GETENV SYSTEM` |

```forth
WORDSETS
S" FILE" ENVIRONMENT? . .       \ -1 -1  => present, true
1.25e1 F.                       \ 12.500000  on FP stack
: BOOM 5 THROW ;  ' BOOM CATCH .  \ 5
3 EXIT-CODE                     \ process return code 3
```

Floats with `.` or `e`/`E` go to the **floating stack** when FLOATING is present (standard-ish). Use `S>F` / `F>S` to cross.

## Command line & exit codes

```bash
./ash script.ash one two
```

```forth
ARGC .          \ 2
0 ARGV TYPE CR  \ one
1 ARGV TYPE CR  \ two
0 EXIT-CODE     \ success   (or 1 EXIT-CODE for failure)
BYE             \ leaves with last EXIT-CODE / default 0
```

## What is classic

| Idea | In Ash |
|------|--------|
| Data + return stacks | `DUP >R R>` |
| Dictionary | `WORDS SEE` |
| Colon defs + immediates | `: ; IF DO ."` |
| CREATE / ALLOT | `VARIABLE CONSTANT @ !` |
| Bases | `HEX DECIMAL 0xFF 16#FF` |

## What is resurrected

- Named errors with stack dump
- Strings as values (`S" ..."`)
- Wordset labels + `ENVIRONMENT?`
- FP stack, file ior codes, `CATCH`/`THROW`
- Host argv / exit codes / env
- Prelude: `FACT FIB GCD` in `lib/prelude.ash`

## Layout

```
ash.py           VM + REPL + CORE kernel
wordsets.py      EXCEPTION FILE FLOATING … HOST
lib/prelude.ash  starter growth
examples/        demo.ash  wordsets.ash
test_ash.py
ash              shell launcher
```

## Mental model

```
input → find word? → execute / compile
      → float lit? → FP stack
      → int lit?   → data stack

colon body = threaded words + (branch / lit / flit)
wordsets   = optional dictionaries of related words
```

## Why bother?

The paid standards encode a good *architecture*: core language + optional wordsets + environmental queries. Ash takes that shape without the invoice — so you can learn, hack, and grow a FORTH that is still *yours*.
