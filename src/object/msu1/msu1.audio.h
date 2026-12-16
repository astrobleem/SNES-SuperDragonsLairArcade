.include "src/config/config.inc"


; Poll counts, independent of NMI (which may be disabled while seeking).
.define MSU1_SEEK_TIMEOUT $ffff
.define MSU1_FILE.TITLE.LEN 21

.struct MSU1_FILE
  ID	ds 6
  TITLE ds 21
  BPP db
  FPS db
  CHAPTERCOUNT db
  CHECKSUM ds 2
  POINTER ds 4
.endst

.struct vars
  currentTrack dw
  audioPlaying db
  audioReady db
.endst

;zp-vars
.enum 0
  iterator INSTANCEOF iteratorStruct
  this INSTANCEOF vars

zpLen ds 0
.ende

;object class static flags, default properties and zero page 
.define CLASS.FLAGS (OBJECT.FLAGS.Present | OBJECT.FLAGS.Singleton)
.define CLASS.PROPERTIES 0
.define CLASS.ZP_LENGTH zpLen

.base BSL
.bank 0 slot 0



