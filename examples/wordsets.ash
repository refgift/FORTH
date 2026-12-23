\ Demonstrate Ash wordsets (Forth-2012 oriented subset)

." === WORDSETS ===" CR
WORDSETS CR

." === ENVIRONMENT? ===" CR
: .ENV ( str -- )
  ENVIRONMENT? IF ." yes " . CR ELSE ." no" CR THEN ;
S" FLOATING" .ENV
S" FILE"      .ENV
S" MAX-N"     .ENV

." === FLOATING ===" CR
3.14159 F. CR
2 S>F 3 S>F F** F. CR
." FSQRT 2 = " 2 S>F FSQRT F. CR

." === EXCEPTION ===" CR
: MAYBE ( n -- )  DUP 0= IF  -10 THROW  THEN  10 * ;
: TRY ( n -- )  ['] MAYBE CATCH  ?DUP IF ." threw " . ELSE . THEN CR ;
0 TRY
5 TRY

." === FILE ===" CR
S" /tmp/ash-wordset-demo.txt" W/O CREATE-FILE THROW
DUP S" hello wordsets" ROT WRITE-LINE THROW
CLOSE-FILE THROW
S" /tmp/ash-wordset-demo.txt" R/O OPEN-FILE THROW
DUP READ-LINE THROW DROP  ." read: " TYPE CR
CLOSE-FILE THROW

." === HOST argv ===" CR
." ARGC=" ARGC . CR
: .ARGV0  ARGC 0> IF ." ARGV0=" 0 ARGV TYPE CR THEN ;
.ARGV0

." === CASE ===" CR
: NUM ( n -- )
  CASE
    1 OF ." one" ENDOF
    2 OF ." two" ENDOF
    ." other=" DUP .
  ENDCASE CR ;
1 NUM 2 NUM 9 NUM

." === done ===" CR
