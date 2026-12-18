; Shared H8SX helpers for band- and mode-aware dynamic TX power (TOOL:PWR, 0xa5)
; and 28-byte operating-screen menu/power toast formatting.
;
; Original code (MIT). Included via `.include "include/dynamic_power.inc"`
; (assembled with `-I <repo_root>`). Patches stay independently installable at
; runtime while sharing one source of truth for resolution and toast layout.

; ---------------------------------------------------------------------------
; DP_DEFINE_RESOLVE_TX_PWR [label]
;   Resolves the active TX VFO's stock power Menu index (16-01..16-06,
;   indices 0x84..0x89) from MAIN's cached TX synthesizer bytes:
;     - synth_tx_pwr_band_group (0xff23af): < 4 -> HF (0x84), >= 4 -> 50 MHz (0x87)
;     - synth_tx_mode_id        (0xff23ab): 0/1 -> +0 (SSB), 4 -> +1 (AM), else +2 (OTHER)
;
;   Output:    r0l = 0x84..0x89
;   Clobbers:  r0
;   Preserves: er1..er6, sp
; ---------------------------------------------------------------------------
.macro DP_DEFINE_RESOLVE_TX_PWR label=dp_resolve_tx_pwr
	.text
	.align 2
\label:
	mov.b	#0x84, r0l		; HF base (16-01)
	mov.b	@synth_tx_pwr_band_group:24, r0h
	cmp.b	#4, r0h
	blo	.Ldp_rtp_mode_\@
	add.b	#3, r0l			; 50 MHz base (16-04)
.Ldp_rtp_mode_\@:
	mov.b	@synth_tx_mode_id:24, r0h
	cmp.b	#2, r0h			; 0/1 (LSB/USB) -> +0
	blo	.Ldp_rtp_done_\@
	inc.b	r0l			; +1 = AM
	cmp.b	#4, r0h			; 4 (AM) -> +1
	beq	.Ldp_rtp_done_\@
	inc.b	r0l			; +2 = CW/FM/RTTY/DATA
.Ldp_rtp_done_\@:
	rts
.endm

; ---------------------------------------------------------------------------
; DP_DEFINE_FORMAT_MENU_TOAST [label]
;   Formats a 28-byte (2 x 14 ASCII) operating-screen center toast box and
;   sets status_overlay_flags bit 0.
;
;   - Power rows 16-01..16-06 (0x84..0x89) always show 1..3 digits + 'W' on
;     line 2, whether opened directly or via TOOL:PWR (auto).
;   - Non-power rows copy the stock formatted value (14 bytes) to line 2.
;   - When r0h != 0 and r0l is in 0x84..0x89, line 1 uses the "AUTO:..."
;     title ("AUTO:HF SSB" .. "AUTO:50M OTHER"); otherwise line 1 copies
;     stock menu_labels[r0l] + 15 (14 bytes).
;
;   Input:     er3 = 28-byte toast buffer
;              r0l = validated Menu index (0x00..0x9e)
;              r0h = auto flag (0 = stock Menu title, non-zero = AUTO:... title)
;   Clobbers:  er0..er3
;   Preserves: er4..er6, sp
;   Symbols:   menu_item_format_value, menu_labels, status_overlay_flags
; ---------------------------------------------------------------------------
.macro DP_DEFINE_FORMAT_MENU_TOAST label=dp_format_menu_toast
	.text
	.align 2
\label:
	stm.l	er4-er6, @-er7		; menu_item_format_value clobbers er4..er6
	mov.l	er3, @-er7		; @(2, er7) = toast_buf
	mov.w	r0, @-er7		; @(0, er7) = (r0h=auto_flag, r0l=menu_idx)

	; Space-fill all 28 bytes of toast_buf.
	mov.b	#28, r1l
	mov.b	#0x20, r0h
.Ldp_blank_\@:
	mov.b	r0h, @er3+
	dec.b	r1l
	bne	.Ldp_blank_\@

	; Stock formats a 15-byte value. Stage it at toast_buf[0..14] so it
	; cannot overrun into the next overlay field.
	mov.l	@(2:16, er7), er3
	mov.w	@er7, r0		; r0l = menu_idx
	jsr	@menu_item_format_value:24

	; Copy formatted value to line 2 (toast_buf[14..27]).
	mov.l	@(2:16, er7), er2	; er2 = toast_buf[0]
	mov.l	er2, er3
	add.l	#14, er3		; er3 = toast_buf[14]
	mov.w	@er7, r0		; r0l = menu_idx
	cmp.b	#0x84, r0l
	blo	.Ldp_choice_\@
	cmp.b	#0x89, r0l
	bhi	.Ldp_choice_\@
	mov.b	#3, r1l			; 1..3 decimal digits
.Ldp_digits_\@:
	mov.b	@er2+, r1h
	cmp.b	#0x30, r1h
	blo	.Ldp_unit_\@
	cmp.b	#0x39, r1h
	bhi	.Ldp_unit_\@
	mov.b	r1h, @er3+
	dec.b	r1l
	bne	.Ldp_digits_\@
.Ldp_unit_\@:
	mov.b	#0x57, r1h		; 'W'
	mov.b	r1h, @er3
	bra	.Ldp_title_\@

.Ldp_choice_\@:
	mov.b	#14, r1l
.Ldp_ch_loop_\@:
	mov.b	@er2+, r1h
	mov.b	r1h, @er3+
	dec.b	r1l
	bne	.Ldp_ch_loop_\@

	; Copy 14-byte title to line 1 (toast_buf[0..13]).
.Ldp_title_\@:
	mov.w	@er7+, r0		; r0h = auto_flag, r0l = menu_idx
	mov.l	@er7+, er2		; er2 = toast_buf[0]
	cmp.b	#0, r0h
	beq	.Ldp_stock_name_\@
	cmp.b	#0x84, r0l
	blo	.Ldp_stock_name_\@
	cmp.b	#0x89, r0l
	bhi	.Ldp_stock_name_\@
	add.b	#0x7c, r0l		; bucket = menu_idx - 0x84 (0..5)
	mov.b	#14, r0h
	mulxu.b	r0h, r0			; r0 = bucket * 14
	extu.l	er0
	add.l	#.Ldp_auto_labels_\@, er0
	bra	.Ldp_copy_name_\@

.Ldp_stock_name_\@:
	mov.b	#35, r0h
	mulxu.b	r0h, r0			; r0 = menu_idx * 35
	extu.l	er0
	add.l	#menu_labels+15, er0

.Ldp_copy_name_\@:
	mov.b	#14, r1l
.Ldp_name_loop_\@:
	mov.b	@er0+, r1h
	mov.b	r1h, @er2+
	dec.b	r1l
	bne	.Ldp_name_loop_\@

	bset	#0, @status_overlay_flags:24
	ldm.l	@er7+, er4-er6
	rts

	.section .rodata
	.align 2
.Ldp_auto_labels_\@:
	.ascii	"AUTO:HF SSB   "
	.ascii	"AUTO:HF AM    "
	.ascii	"AUTO:HF OTHER "
	.ascii	"AUTO:50M SSB  "
	.ascii	"AUTO:50M AM   "
	.ascii	"AUTO:50M OTHER"
	.text
.endm
