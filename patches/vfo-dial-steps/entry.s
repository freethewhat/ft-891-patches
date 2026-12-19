; FT-891 MAIN 01-10: VFO Dial Steps (patches/vfo-dial-steps)
;
; Extends Menu 14-02 (SSB), Menu 14-03 (AM), and Menu 14-05 (CW/RTTY/DATA)
; with 50 Hz, 100 Hz, and 10Hz/1kHz tuning steps:
;   - 14-02 (SSB):          2Hz, 5Hz, 10Hz (def), 50Hz, 100Hz, 10Hz/1kHz
;   - 14-03 (AM):           10Hz (def), 50Hz, 100Hz, 10Hz/1kHz
;                           (CAT EX1403 stays stock-compatible: 0=10Hz, 1=100Hz, 2=50Hz, 3=10Hz/1kHz)
;   - 14-05 (CW/RTTY/DATA): 2Hz, 5Hz (def), 10Hz, 50Hz, 100Hz, 10Hz/1kHz
;
; Normal vs. [FAST] step table (unified index 0..5):
;   0 (2Hz):       2 Hz normal /  100 Hz FAST   (Clarifier:  2 Hz)
;   1 (5Hz):       5 Hz normal /  100 Hz FAST   (Clarifier:  5 Hz)
;   2 (10Hz):     10 Hz normal /  100 Hz FAST   (Clarifier: 10 Hz)
;   3 (50Hz):     50 Hz normal /  500 Hz FAST   (Clarifier: 10 Hz cap)
;   4 (100Hz):   100 Hz normal / 1000 Hz FAST   (Clarifier: 10 Hz cap)
;   5 (10Hz/1kHz):10 Hz normal / 1000 Hz FAST   (Clarifier: 10 Hz)
;
; Storage (0 B extra RAM, 0 B extra FRAM; 100% inside the 200-byte stock menu
; block so menu saves, factory resets, and Operating Profiles stay atomic and
; rollback-safe with stock bits 7..6 and 5..4 strictly in {0, 1, 2}):
;   - 14-02: menu_dial_step_flags (0xFF8DAB) bits 7..6 + unused bit 1
;   - 14-03: menu_dial_step_flags (0xFF8DAB) bit 3 + unused bit 0
;   - 14-05: menu_dial_step_flags (0xFF8DAB) bits 5..4 + unused bit 7 of
;            menu_am_fm_ch_step_flags (0xFF8DAC; stock 14-06/14-07 use bits 5..0)

	.h8300sx
	.section .text
	.align 2

	.global _vds_ssb_cw_step
	.global _vds_am_step
	.global _vds_clar_step

	.global _vds_1402_inc, _vds_1402_dec, _vds_1402_is_default
	.global _vds_1402_reset, _vds_1402_format, _vds_1402_cat_write, _vds_1402_cat_read

	.global _vds_1403_inc, _vds_1403_dec, _vds_1403_is_default
	.global _vds_1403_reset, _vds_1403_format, _vds_1403_cat_write, _vds_1403_cat_read

	.global _vds_1405_inc, _vds_1405_dec, _vds_1405_is_default
	.global _vds_1405_reset, _vds_1405_format, _vds_1405_cat_write, _vds_1405_cat_read

; ---------------------------------------------------------------------------
; Bitfield encode/decode helpers (all preserve er1..er6; clobber er0)
; ---------------------------------------------------------------------------

; Output: r0l = 0..5
vds_get_1402:
	mov.b	@menu_dial_step_flags:24, r0l
	mov.b	r0l, r0h
	shlr.b	#2, r0l
	shlr.b	#2, r0l
	shlr.b	#2, r0l
	and.b	#0x03, r0l
	cmp.b	#3, r0l
	blo	.Lg1402_ok
	mov.b	#2, r0l
.Lg1402_ok:
	btst	#1, r0h
	beq	.Lg1402_done
	add.b	#3, r0l
.Lg1402_done:
	rts

; Input: r0l = 0..5
vds_set_1402:
	mov.b	@menu_dial_step_flags:24, r0h
	and.b	#0x3d, r0h		; clear bits 7..6 and bit 1
	cmp.b	#3, r0l
	blo	.Ls1402_lo
	add.b	#0xfd, r0l		; subtract 3
	or.b	#0x02, r0h
.Ls1402_lo:
	shll.b	#2, r0l
	shll.b	#2, r0l
	shll.b	#2, r0l
	or.b	r0l, r0h
	mov.b	r0h, @menu_dial_step_flags:24
	rts

; Output: r0l = 0..3 (UI ascending order: 0=10Hz, 1=50Hz, 2=100Hz, 3=10Hz/1kHz)
vds_get_1403:
	mov.b	@menu_dial_step_flags:24, r0h
	sub.b	r0l, r0l
	btst	#3, r0h
	beq	.Lg1403_b0
	or.b	#0x02, r0l
.Lg1403_b0:
	btst	#0, r0h
	beq	.Lg1403_done
	or.b	#0x01, r0l
.Lg1403_done:
	rts

; Input: r0l = 0..3
vds_set_1403:
	mov.b	@menu_dial_step_flags:24, r0h
	and.b	#0xf6, r0h		; clear bit 3 and bit 0
	btst	#1, r0l
	beq	.Ls1403_b0
	or.b	#0x08, r0h
.Ls1403_b0:
	btst	#0, r0l
	beq	.Ls1403_store
	or.b	#0x01, r0h
.Ls1403_store:
	mov.b	r0h, @menu_dial_step_flags:24
	rts

; Output: r0l = 0..5
vds_get_1405:
	mov.b	@menu_dial_step_flags:24, r0l
	shlr.b	#2, r0l
	shlr.b	#2, r0l
	and.b	#0x03, r0l
	cmp.b	#3, r0l
	blo	.Lg1405_ok
	mov.b	#2, r0l
.Lg1405_ok:
	btst	#7, @menu_am_fm_ch_step_flags:24
	beq	.Lg1405_done
	add.b	#3, r0l
.Lg1405_done:
	rts

; Input: r0l = 0..5
vds_set_1405:
	cmp.b	#3, r0l
	blo	.Ls1405_lo
	add.b	#0xfd, r0l		; subtract 3
	bset	#7, @menu_am_fm_ch_step_flags:24
	bra	.Ls1405_store
.Ls1405_lo:
	bclr	#7, @menu_am_fm_ch_step_flags:24
.Ls1405_store:
	shll.b	#2, r0l
	shll.b	#2, r0l
	mov.b	@menu_dial_step_flags:24, r0h
	and.b	#0xcf, r0h		; clear bits 5..4
	or.b	r0l, r0h
	mov.b	r0h, @menu_dial_step_flags:24
	rts

; ---------------------------------------------------------------------------
; VFO tuning step & Clarifier hooks
; ---------------------------------------------------------------------------

; Input: r0l = unified index 0..5. Output: er1 = step in Hz.
vds_lookup_step_hz:
	shll.b	r0l
	extu.w	r0
	extu.l	er0
	mov.l	#_vds_steps_normal, er1
	btst	#7, @fast_and_lock_flags:24
	beq	.Lls_load
	mov.l	#_vds_steps_fast, er1
.Lls_load:
	add.l	er0, er1
	mov.w	@er1, r1
	extu.l	er1
	rts

; Hook at 0x02765e (jmp tail-call from vfo_get_tuning_step_hz SSB/CW/RTTY/DATA)
_vds_ssb_cw_step:
	jsr	@mode_is_ssb:24
	bne	.Lsc_cw
	bsr	vds_get_1402:16
	bra	vds_lookup_step_hz:16
.Lsc_cw:
	bsr	vds_get_1405:16
	bra	vds_lookup_step_hz:16

; Hook at 0x027686 (jmp tail-call from vfo_get_tuning_step_hz AM)
_vds_am_step:
	bsr	vds_get_1403:16
	add.b	#2, r0l
	bra	vds_lookup_step_hz:16

; Hook at 0x027404 (jsr from clarifier_step_by_knob): cap Clarifier at <= 10 Hz
_vds_clar_step:
	jsr	@mode_is_ssb:24
	bne	.Lcl_cw
	bsr	vds_get_1402:16
	bra	.Lcl_cap
.Lcl_cw:
	bsr	vds_get_1405:16
.Lcl_cap:
	cmp.b	#0, r0l
	beq	.Lcl_2
	cmp.b	#1, r0l
	beq	.Lcl_5
	mov.w	#10, r1
	rts
.Lcl_2:
	mov.w	#2, r1
	rts
.Lcl_5:
	mov.w	#5, r1
	rts

; ---------------------------------------------------------------------------
; Menu jump-table handlers: 14-02 (SSB), 14-03 (AM), 14-05 (CW/RTTY/DATA)
; ---------------------------------------------------------------------------

_vds_1402_inc:
	bsr	vds_get_1402:16
	cmp.b	#5, r0l
	bhs	.Lret:16
	inc.b	r0l
	bra	vds_set_1402:16

_vds_1402_dec:
	bsr	vds_get_1402:16
	cmp.b	#0, r0l
	beq	.Lret:16
	dec.b	r0l
	bra	vds_set_1402:16

_vds_1403_inc:
	bsr	vds_get_1403:16
	cmp.b	#3, r0l
	bhs	.Lret:16
	inc.b	r0l
	bra	vds_set_1403:16

_vds_1403_dec:
	bsr	vds_get_1403:16
	cmp.b	#0, r0l
	beq	.Lret:16
	dec.b	r0l
	bra	vds_set_1403:16

_vds_1405_inc:
	bsr	vds_get_1405:16
	cmp.b	#5, r0l
	bhs	.Lret:16
	inc.b	r0l
	bra	vds_set_1405:16

_vds_1405_dec:
	bsr	vds_get_1405:16
	cmp.b	#0, r0l
	beq	.Lret:16
	dec.b	r0l
	bra	vds_set_1405:16

.Lret:
	rts

_vds_1402_is_default:
	bsr	vds_get_1402:16
	cmp.b	#2, r0l
	bra	.Ldef_ccr:16

_vds_1403_is_default:
	bsr	vds_get_1403:16
	cmp.b	#0, r0l
	bra	.Ldef_ccr:16

_vds_1405_is_default:
	bsr	vds_get_1405:16
	cmp.b	#1, r0l
.Ldef_ccr:
	beq	.Lret_c1
.Lret_c0:
	andc	#0xfe, ccr
	rts
.Lret_c1:
	orc	#0x01, ccr
	rts

_vds_1402_reset:
	mov.b	#2, r0l
	bra	vds_set_1402:16

_vds_1403_reset:
	sub.b	r0l, r0l
	bra	vds_set_1403:16

_vds_1405_reset:
	mov.b	#1, r0l
	bra	vds_set_1405:16

_vds_1402_format:
	bsr	vds_get_1402:16
	bra	.Lfmt_common:16

_vds_1403_format:
	bsr	vds_get_1403:16
	add.b	#2, r0l
	bra	.Lfmt_common:16

_vds_1405_format:
	bsr	vds_get_1405:16
.Lfmt_common:
	mov.b	#15, r2l
	mulxu.b	r2l, r0
	extu.l	er0
	mov.l	#_vds_labels, er1
	add.l	er0, er1
	mov.b	#15, r0h
	mov.l	er3, er2
	jmp	@menu_fmt_copy:24

_vds_1402_cat_write:
	mov.b	@cat_param_buf:24, r0l
	add.b	#0xd0, r0l		; subtract '0' (0x30)
	cmp.b	#6, r0l
	bhs	.Lret_c0:16
	bsr	vds_set_1402:16
	bra	.Lret_c1:16

_vds_1403_cat_write:
	mov.b	@cat_param_buf:24, r0l
	add.b	#0xd0, r0l		; subtract '0' (0x30)
	cmp.b	#4, r0l
	bhs	.Lret_c0:16
	bsr	vds_swap_1403_cat_ui:16
	bsr	vds_set_1403:16
	bra	.Lret_c1:16

_vds_1405_cat_write:
	mov.b	@cat_param_buf:24, r0l
	add.b	#0xd0, r0l		; subtract '0' (0x30)
	cmp.b	#6, r0l
	bhs	.Lret_c0:16
	bsr	vds_set_1405:16
	bra	.Lret_c1:16

_vds_1402_cat_read:
	bsr	vds_get_1402:16
	jmp	@menu_cat_ex_send_digit:24

_vds_1403_cat_read:
	bsr	vds_get_1403:16
	bsr	vds_swap_1403_cat_ui:16
	jmp	@menu_cat_ex_send_digit:24

_vds_1405_cat_read:
	bsr	vds_get_1405:16
	jmp	@menu_cat_ex_send_digit:24

; Self-inverse map between 14-03 UI index (0..3) and stock-compatible CAT digit:
;   0 <-> 0 (10Hz), 1 <-> 2 (50Hz), 2 <-> 1 (100Hz), 3 <-> 3 (10Hz/1kHz)
vds_swap_1403_cat_ui:
	cmp.b	#1, r0l
	beq	.Lsw_flip
	cmp.b	#2, r0l
	bne	.Lsw_done
.Lsw_flip:
	xor.b	#0x03, r0l
.Lsw_done:
	rts

; ---------------------------------------------------------------------------
; Constant tables
; ---------------------------------------------------------------------------
	.section .rodata
	.align 2
_vds_steps_normal:
	.word	2, 5, 10, 50, 100, 10
_vds_steps_fast:
	.word	100, 100, 100, 500, 1000, 1000

_vds_labels:
	.ascii	"2Hz            "
	.ascii	"5Hz            "
	.ascii	"10Hz           "
	.ascii	"50Hz           "
	.ascii	"100Hz          "
	.ascii	"10Hz/1kHz      "
