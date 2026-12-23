\ Ash demo - resurrection in a few breaths
\ Run:  ./ash examples/demo.ash   or   python3 ash.py examples/demo.ash
\ Comments:  \ line    ( paren )    # line too

." Ash: FORTH risen" CR
." principles: stack = whiteboard, dictionary = language" CR CR

." 3 SQUARE = " 3 SQUARE . CR
." 5 FACT   = " 5 FACT . CR
." 10 FIB   = " 10 FIB . CR
." 100 SUM-TO = " 100 SUM-TO . CR
." GCD 48 18 = " 48 18 GCD . CR CR

." box 8:" CR 8 BOX

\ extend the language under your feet
: DOUBLE ( n -- n*2 )  2* ;
: QUADRUPLE DOUBLE DOUBLE ;
." 6 QUADRUPLE = " 6 QUADRUPLE . CR

\ VALUE / TO - modern named cells
99 VALUE AGE
." AGE " AGE . CR
40 TO AGE
." AGE now " AGE . CR

\ conditional
: BUZZ? ( n -- )
  DUP 5 MOD 0= IF ." buzz " DROP ELSE . THEN ;
: SHOW-BUZZ  ." 1..12: "  13 1 DO I BUZZ? LOOP CR ;
SHOW-BUZZ

." ok - try the REPL: ./ash" CR
