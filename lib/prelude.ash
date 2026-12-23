\ Ash prelude — words grown on the two principles
\ stack is the whiteboard · dictionary is the language

\ --- arithmetic candy ---
: 2*     ( n -- n*2 )   2 * ;
: 2/     ( n -- n/2 )   2 / ;
: SQUARE ( n -- n^2 )   DUP * ;
: CUBE   ( n -- n^3 )   DUP SQUARE * ;

\ --- range test: lo <= n < hi ---
: WITHIN ( n lo hi -- flag )
  >R OVER <=  SWAP R> <  AND ;

\ --- peek a variable ---
: ?  ( addr -- )  @ . ;

\ --- factorial (RECURSE) ---
: FACT ( n -- n! )
  DUP 1 <= IF DROP 1 ELSE DUP 1- RECURSE * THEN ;

\ --- fibonacci ---
: FIB ( n -- f )
  DUP 2 < IF EXIT THEN
  DUP 1- RECURSE  SWAP 2 - RECURSE  + ;

\ --- sum 1..n ---
: SUM-TO ( n -- sum )
  0 SWAP 1+ 1 DO I + LOOP ;

\ --- gcd (Euclid) ---
: GCD ( a b -- g )
  BEGIN DUP WHILE  SWAP OVER MOD  REPEAT DROP ;

\ --- stars / box ---
: STARS ( n -- )  0 DO 42 EMIT LOOP ;
: BOX ( n -- )
  DUP STARS CR
  DUP 2 - 0 DO
    42 EMIT  DUP 2 - SPACES 42 EMIT CR
  LOOP
  STARS CR ;
