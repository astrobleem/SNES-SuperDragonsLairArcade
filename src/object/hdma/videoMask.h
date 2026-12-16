.include "src/config/config.inc"

.struct vars
  buffer.window12Sel db
  buffer.windowObjSel db
  buffer.windowMainscreen db
.endst
		 
;zp-vars
.enum 0
  iterator INSTANCEOF iteratorStruct
  hdma INSTANCEOF hdmaStruct
  this INSTANCEOF vars
zpLen ds 0
.ende

;object class static flags, default properties and zero page 
.define CLASS.FLAGS OBJECT.FLAGS.Present
.define CLASS.PROPERTIES OBJECT.PROPERTIES.isHdma
.define CLASS.ZP_LENGTH zpLen

.base BSL
.bank 0 slot 0

; HDMA sets a full-width black mask outside the 160 video rows.
; The visible run is split because one HDMA entry can span at most 127 lines.
.section "VideoMaskTable.pal" superfree
VideoMaskTable.pal:
  .db VIDEO.TOP.PAL, $00, $ff
  .db $7f, $01, $00
  .db VIDEO.HEIGHT-$7f, $01, $00
  .db 224-IRQ.VPOS.PAL, $00, $ff
  .db $00
.ends

.section "VideoMaskTable.ntsc" superfree
VideoMaskTable.ntsc:
  .db VIDEO.TOP.NTSC, $00, $ff
  .db $7f, $01, $00
  .db VIDEO.HEIGHT-$7f, $01, $00
  .db 224-IRQ.VPOS.NTSC, $00, $ff
  .db $00
.ends
