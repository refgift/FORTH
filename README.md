# Ash — a resurrected FORTH

FORTH is about 56 years old. Ash keeps the soul and rebuilds the body.

## Two principles (where resurrection starts)

1. **The stack is the whiteboard.**  
   Values live on a stack. Words rearrange them. No argument lists — composition is juxtaposition.

2. **The dictionary is the language.**  
   Every name is a word. Colon definitions grow the language under your feet:

```forth
: SQUARE ( n -- n^2 )  DUP * ;
5 SQUARE .
```

Everything else hangs from those two: compilation, control flow, memory, the host.

## Quick start

```bash
python3 ash.py                 # REPL
python3 ash.py examples/demo.ash
python3 ash.py -c '3 4 + . CR'
python3 test_ash.py            # self-test
```

```
ash> 3 4 + .
 7  ok
ash> : FACT DUP 1 <= IF DROP 1 ELSE DUP 1- RECURSE * THEN ;
 ok
ash> 6 FACT .
 720  ok
ash> WORDS
ash> HELP
ash> BYE
```

## What is classic

| Idea | In Ash |
|------|--------|
| Data stack + return stack | `DUP DROP SWAP >R R>` |
| Dictionary of words | `WORDS` `SEE` |
| Colon definitions | `: name ... ;` |
| Immediate words | `IF` `DO` `."` compile-time |
| Create / allot / cells | `VARIABLE` `CREATE` `ALLOT` `@` `!` |
| Bases | `HEX` `DECIMAL` `BINARY` `0xFF` `2#1010` |
| Extensibility | define new words in terms of old ones |

## What is resurrected (modern bones)

- **Named faults** — stack underflow, undefined word, unclosed `IF`, with stack dump
- **Strings as values** — `S" hello"` pushes a real string; `TYPE` prints it
- **VALUE / TO** — mutable named cells without address arithmetic
- **Floats** when useful — `3.14 2 *`
- **Host bridge** — `INCLUDE file.ash` · `S" ls" SHELL` · UTF-8 source
- **HELP** map instead of a dead listing
- **Prelude** — `FACT` `FIB` `GCD` `SUM-TO` `SQUARE` in `lib/prelude.ash`

## Mental model

```
  input ──► outer interpreter ──► find word? ──► execute / compile
                     │
                     └► number? ──► push / literal
                     
  colon body = threaded list of words + branch ops
  IF/ELSE/THEN · BEGIN/UNTIL/WHILE/REPEAT · DO/LOOP patch branches at compile time
```

## Example: grow the language

```forth
: EVEN? ( n -- flag )  2 MOD 0= ;
: FIZZBUZZ ( n -- )
  DUP 15 MOD 0= IF DROP ." fizzbuzz " EXIT THEN
  DUP  3 MOD 0= IF DROP ." fizz "     EXIT THEN
  DUP  5 MOD 0= IF DROP ." buzz "     EXIT THEN
  . ;
: RUN  31 1 DO I FIZZBUZZ LOOP CR ;
RUN
```

## Layout

```
ash.py              virtual machine + REPL
lib/prelude.ash     starter dictionary growth
examples/demo.ash   short tour
test_ash.py         unit tests
README.md           this file
```

## Why resurrect FORTH at all?

Because the two principles still cut:

- **Stack** forces you to see data flow.
- **Dictionary** forces you to name ideas and compose them.

Ash is small enough to read in one sitting and open enough to extend until it is *your* language — which was always the FORTH idea.
