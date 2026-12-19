; H8SX CPU simulator test harness for patches/vfo-dial-steps/entry.s
	.h8300sx
	.section .bss
	.align 2
	.global cat_param_buf, fast_and_lock_flags
	.global menu_dial_step_flags, menu_am_fm_ch_step_flags

cat_param_buf:			.space 4
fast_and_lock_flags:		.space 1
menu_dial_step_flags:		.space 1
menu_am_fm_ch_step_flags:	.space 1

mock_is_ssb:			.space 1
mock_cat_digit:			.space 1
fmt_out:			.space 16

	.text
	.align 2
	.global _main, mode_is_ssb, menu_cat_ex_send_digit, menu_fmt_copy

; Mock: Z=1 if mock_is_ssb != 0, Z=0 otherwise (matching stock 0x003e22)
mode_is_ssb:
	mov.b	@mock_is_ssb:24, r6l
	cmp.b	#1, r6l
	rts

; Mock: menu_cat_ex_send_digit(r0l = 0..9) -> stores ASCII digit in mock_cat_digit
menu_cat_ex_send_digit:
	or.b	#0x30, r0l
	mov.b	r0l, @mock_cat_digit:24
	rts

; Mock: menu_fmt_copy(er1=src, er2=dst, r0h=count)
menu_fmt_copy:
	mov.b	r0h, r0h
	beq	.Lfc_done
.Lfc_loop:
	mov.b	@er1+, r0l
	mov.b	r0l, @er2+
	dec.b	r0h
	bne	.Lfc_loop
.Lfc_done:
	rts

reset_state:
	mov.b	#0x94, r0l		; stock default: 14-02=10Hz, 14-05=5Hz, 14-03=10Hz, 14-04=100Hz
	mov.b	r0l, @menu_dial_step_flags:24
	mov.b	#0x35, r0l		; non-zero stock 14-06/14-07 bits 5..0, bit 7 = 0
	mov.b	r0l, @menu_am_fm_ch_step_flags:24
	sub.b	r0l, r0l
	mov.b	r0l, @fast_and_lock_flags:24
	mov.b	r0l, @mock_cat_digit:24
	rts

_main:
	; --- Test 1: Stock defaults & register preservation ---
	bsr	reset_state:16
	mov.l	#0x11223344, er4
	mov.l	#0x55667788, er5
	mov.l	#0x99aabbcc, er6

	jsr	@_vds_1402_is_default:24
	bcc	.Lf1
	jsr	@_vds_1403_is_default:24
	bcc	.Lf1
	jsr	@_vds_1405_is_default:24
	bcc	.Lf1

	cmp.l	#0x11223344, er4
	bne	.Lf1
	cmp.l	#0x55667788, er5
	bne	.Lf1
	cmp.l	#0x99aabbcc, er6
	bne	.Lf1

	; --- Test 2: 14-02 SSB inc/dec, CAT write/read, normal & FAST steps, Clarifier cap ---
	mov.b	#1, r0l
	mov.b	r0l, @mock_is_ssb:24

	mov.b	#'3', r0l
	mov.b	r0l, @cat_param_buf:24
	jsr	@_vds_1402_cat_write:24
	bcc	.Lf2
	jsr	@_vds_1402_is_default:24
	bcs	.Lf2
	jsr	@_vds_1402_cat_read:24
	mov.b	@mock_cat_digit:24, r0l
	cmp.b	#'3', r0l
	bne	.Lf2

	jsr	@_vds_ssb_cw_step:24
	cmp.l	#50, er1
	bne	.Lf2
	mov.b	#0x80, r0l
	mov.b	r0l, @fast_and_lock_flags:24
	jsr	@_vds_ssb_cw_step:24
	cmp.l	#500, er1
	bne	.Lf2
	jsr	@_vds_clar_step:24
	cmp.w	#10, r1
	bne	.Lf2

	jsr	@_vds_1402_inc:24
	jsr	@_vds_1402_inc:24
	jsr	@_vds_1402_inc:24		; clamped at 5
	jsr	@_vds_1402_cat_read:24
	mov.b	@mock_cat_digit:24, r0l
	cmp.b	#'5', r0l
	bne	.Lf2

	jsr	@_vds_ssb_cw_step:24
	cmp.l	#1000, er1
	bne	.Lf2
	sub.b	r0l, r0l
	mov.b	r0l, @fast_and_lock_flags:24
	jsr	@_vds_ssb_cw_step:24
	cmp.l	#10, er1
	bne	.Lf2
	mov.l	#fmt_out, er3
	jsr	@_vds_1402_format:24
	mov.b	@fmt_out+4:24, r0l
	cmp.b	#'/', r0l
	bne	.Lf2
	mov.b	@fmt_out+5:24, r0l
	cmp.b	#'1', r0l
	bne	.Lf2

	mov.b	#'6', r0l
	mov.b	r0l, @cat_param_buf:24
	jsr	@_vds_1402_cat_write:24
	bcs	.Lf2

	jsr	@_vds_1402_reset:24
	jsr	@_vds_1402_is_default:24
	bcc	.Lf2

	bra	.Ltest3
.Lf1:
	mov.l	#1, er0
	rts
.Lf2:
	mov.l	#2, er0
	rts

.Ltest3:
	; --- Test 3: 14-03 AM ascending scroll + stock-compatible CAT ---
	jsr	@_vds_1403_inc:24
	jsr	@_vds_1403_cat_read:24
	mov.b	@mock_cat_digit:24, r0l
	cmp.b	#'2', r0l
	bne	.Lf3
	sub.b	r0l, r0l
	mov.b	r0l, @fast_and_lock_flags:24
	jsr	@_vds_am_step:24
	cmp.l	#50, er1
	bne	.Lf3
	mov.b	#0x80, r0l
	mov.b	r0l, @fast_and_lock_flags:24
	jsr	@_vds_am_step:24
	cmp.l	#500, er1
	bne	.Lf3

	mov.b	#'1', r0l
	mov.b	r0l, @cat_param_buf:24
	jsr	@_vds_1403_cat_write:24
	bcc	.Lf3
	jsr	@_vds_am_step:24
	cmp.l	#1000, er1
	bne	.Lf3
	sub.b	r0l, r0l
	mov.b	r0l, @fast_and_lock_flags:24
	jsr	@_vds_am_step:24
	cmp.l	#100, er1
	bne	.Lf3

	mov.b	#'3', r0l
	mov.b	r0l, @cat_param_buf:24
	jsr	@_vds_1403_cat_write:24
	bcc	.Lf3
	jsr	@_vds_am_step:24
	cmp.l	#10, er1
	bne	.Lf3
	mov.b	#0x80, r0l
	mov.b	r0l, @fast_and_lock_flags:24
	jsr	@_vds_am_step:24
	cmp.l	#1000, er1
	bne	.Lf3

	mov.b	#'4', r0l
	mov.b	r0l, @cat_param_buf:24
	jsr	@_vds_1403_cat_write:24
	bcs	.Lf3

	; --- Test 4: 14-05 CW/RTTY/DATA via 0xFF8DAC bit 7 (preserves 14-06/14-07 bits 5..0) ---
	sub.b	r0l, r0l
	mov.b	r0l, @mock_is_ssb:24
	mov.b	r0l, @fast_and_lock_flags:24

	mov.b	#'5', r0l
	mov.b	r0l, @cat_param_buf:24
	jsr	@_vds_1405_cat_write:24
	bcc	.Lf4
	mov.b	@menu_am_fm_ch_step_flags:24, r0l
	cmp.b	#0xb5, r0l		; bit 7 set, bits 6..0 (0x35) untouched
	bne	.Lf4

	jsr	@_vds_1405_cat_read:24
	mov.b	@mock_cat_digit:24, r0l
	cmp.b	#'5', r0l
	bne	.Lf4
	mov.b	#0x80, r0l
	mov.b	r0l, @fast_and_lock_flags:24
	jsr	@_vds_ssb_cw_step:24
	cmp.l	#1000, er1
	bne	.Lf4
	jsr	@_vds_clar_step:24
	cmp.w	#10, r1
	bne	.Lf4

	; Reset restores default 5Hz and clears bit 7 while preserving 0x35
	jsr	@_vds_1405_reset:24
	mov.b	@menu_am_fm_ch_step_flags:24, r0l
	cmp.b	#0x35, r0l
	bne	.Lf4
	jsr	@_vds_1405_is_default:24
	bcc	.Lf4
	jsr	@_vds_clar_step:24
	cmp.w	#5, r1
	bne	.Lf4

	sub.l	er0, er0
	rts

.Lf3:
	mov.l	#3, er0
	rts
.Lf4:
	mov.l	#4, er0
	rts
