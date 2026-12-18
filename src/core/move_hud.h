.include "src/config/config.inc"

; The old player and movie classes own the score, lives and time.
; Store copies only for drawing the OBJ overlay.
.ramsection "move HUD state" bank 0 slot 1
moveHud.active dw
moveHud.paused dw
moveHud.score dw
moveHud.lives dw
moveHud.input dw
moveHud.startFrame dw
moveHud.endFrame dw
moveHud.width dw
moveHud.meter dw
moveHud.feedback dw
moveHud.flash dw
moveHud.layout dw
moveHud.lastMeter dw
moveHud.lastScore dw
moveHud.lastHeader dw
moveHud.loadAtlas dw
moveHud.loadColors dw
moveHud.vramId db
.ends

.base BSL
.bank 0 slot 0
