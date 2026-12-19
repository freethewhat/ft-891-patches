; FT-891 MAIN 01-10: Clarifier Long-Press XIT Toggle (patches/clar-xit).
;
; Original freestanding H8SX assembly (MIT).
;
; Extends front-panel [CLAR] (key 4) via key-bus slots press[4], short_release[4],
; and long_hold[4] while leaving f_chord[4] ([F]+[CLAR]) untouched for softkey-pages.
;
; Temporary RAM state (1 B at clar_xit_state, 0xff8f4e):
;   bit 7 (0x80): override active (0 = use saved Menu 05-18, 1 = use bits 1..0)
;   bit 6 (0x40): current [CLAR] press was deferred on the normal RX screen
;   bits 1..0:    temporary Clarifier mode when bit 7 is set (0 = RX, 1 = TX)
;
; Saved Menu 05-18 CLAR SELECT (0xff8d80) is never mutated in RAM or FRAM.
; Hooks at vfo_apply_rx_clarifier_offset (0x0267a4), vfo_apply_tx_clarifier_offset
; (0x0267c4), and panel_build_operating_payload (0x022c62) resolve the effective
; Clarifier mode and automatically clear bit 7 whenever Clarifier is OFF.

	.h8300sx
	.include "include/rx_guards.inc"

	.section .text
	.align 2

	.global _cx_effective_mode
	.global _cx_press
	.global _cx_short_release
	.global _cx_long_hold
	.global _cx_rx_clar
	.global _cx_tx_clar
	.global _cx_panel_clar

	RX_GUARD_DEFINE_WALKER

; ---------------------------------------------------------------------------
; cx_effective_mode
;   Output: r0l = effective Clarifier select (0=RX, 1=TX, 2=TRX), Z set iff 0.
;   Preserves: er1..er6.
; ---------------------------------------------------------------------------
_cx_effective_mode:
cx_effective_mode:
	mov.b	@clar_xit_state:24, r0l
	btst	#7, r0l
	bne	.Lcem_ovr:8
	mov.b	@menu_clar_select:24, r0l
.Lcem_ovr:
	and.b	#0x03, r0l
	rts

; ---------------------------------------------------------------------------
; cx_is_eligible
;   Output: r0l = 1 (Z clear) on normal idle RX screen; else r0l = 0 (Z set).
;   Clobbers: er0, er2, er3. Preserves: er1, er4..er6.
; ---------------------------------------------------------------------------
cx_is_eligible:
	mov.l	#cx_normal_guards, er2
	bsr	rx_guard_walk:16
	beq	.Lcie_no:8
	jsr	@tx_rx_is_idle_or_rx_check:24
	bne	.Lcie_no:8
	mov.b	#1, r0l
	rts
.Lcie_no:
	sub.b	r0l, r0l
	rts

; ---------------------------------------------------------------------------
; key-bus press[4] (0x40010): _cx_press
;   On normal idle RX screen, arm and consume press so short/long decide action.
;   In menus, popups, scope, scan, or TX, return 0 for instant stock behavior.
; ---------------------------------------------------------------------------
_cx_press:
	bclr	#6, @clar_xit_state:24
	bsr	cx_is_eligible:16
	beq	.Lcp_stock:8
	bset	#6, @clar_xit_state:24
	mov.b	#1, r0l
	rts
.Lcp_stock:
	sub.b	r0l, r0l
	rts

; ---------------------------------------------------------------------------
; key-bus short_release[4] (0x40090): _cx_short_release
;   OFF -> turn Clarifier ON in saved Menu 05-18 mode (offset preserved).
;   ON  -> turn Clarifier OFF and clear temporary override (offset preserved).
; ---------------------------------------------------------------------------
_cx_short_release:
	btst	#6, @clar_xit_state:24
	beq	.Lcsr_pass:8
	bclr	#6, @clar_xit_state:24
	bsr	cx_is_eligible:16
	beq	.Lcsr_done:8
	bclr	#7, @clar_xit_state:24
	stm.l	er4-er6, @-er7
	jsr	@key_press_dispatch:24
	ldm.l	@er7+, er4-er6
.Lcsr_done:
	mov.b	#1, r0l
	rts
.Lcsr_pass:
	sub.b	r0l, r0l
	rts

; ---------------------------------------------------------------------------
; key-bus long_hold[4] (0x40110): _cx_long_hold
;   OFF -> turn Clarifier ON directly in temporary RAM TX (XIT) mode.
;   ON  -> toggle effective mode RX (0) <-> TX (1) in RAM, keeping Clarifier ON
;          and keeping clarifier_offset_hz intact.
; ---------------------------------------------------------------------------
_cx_long_hold:
	btst	#6, @clar_xit_state:24
	beq	.Lclh_pass:16
	bclr	#6, @clar_xit_state:24
	bsr	cx_is_eligible:16
	beq	.Lclh_done:16

	stm.l	er4-er6, @-er7
	jsr	@vfo_load_rx:24
	btst	#7, @clarifier_flags:24
	bne	.Lclh_is_on:16

	; Clarifier OFF -> arm temporary TX (1) override unless saved 05-18 is TX.
	mov.b	@menu_clar_select:24, r0l
	and.b	#0x03, r0l
	cmp.b	#1, r0l
	beq	.Lclh_off_saved_tx:8
	mov.b	#0x81, r0l
	bra	.Lclh_off_store:8
.Lclh_off_saved_tx:
	sub.b	r0l, r0l
.Lclh_off_store:
	mov.b	r0l, @clar_xit_state:24
	jsr	@key_press_dispatch:24
	; If stock aborted (e.g. empty memory channel), drop override cleanly.
	btst	#7, @clarifier_flags:24
	beq	.Lclh_off_aborted:8
	jsr	@beep_long_hold_confirm:24
	bset	#0, @key_event_flags:24
	bra	.Lclh_pop_done:8
.Lclh_off_aborted:
	sub.b	r0l, r0l
	mov.b	r0l, @clar_xit_state:24
	bset	#0, @key_event_flags:24
	bra	.Lclh_pop_done:8

.Lclh_is_on:
	; Clarifier ON -> toggle RX (0) <-> TX (1); TRX (2) switches to TX (1).
	bsr	cx_effective_mode:16
	cmp.b	#1, r0l
	beq	.Lclh_to_rx:8
	mov.b	#1, r1l
	bra	.Lclh_store_toggle:8
.Lclh_to_rx:
	sub.b	r1l, r1l
.Lclh_store_toggle:
	mov.b	@menu_clar_select:24, r0l
	and.b	#0x03, r0l
	cmp.b	r1l, r0l
	beq	.Lclh_matches_saved:8
	or.b	#0x80, r1l
	bra	.Lclh_write_state:8
.Lclh_matches_saved:
	sub.b	r1l, r1l
.Lclh_write_state:
	mov.b	r1l, @clar_xit_state:24
	jsr	@panel_popup_aux_close:24
	jsr	@toast_overlay_clear:24
	mov.b	#3, r0l
	mov.b	r0l, @softkey_saved_slot_idx:24
	mov.b	#0x2b, r0l
	jsr	@softkey_assign_and_save:24
	jsr	@vfo_mark_dirty:24
	bset	#0, @panel_tx_trigger_flags:24
	jsr	@beep_long_hold_confirm:24
	bset	#0, @key_event_flags:24

.Lclh_pop_done:
	ldm.l	@er7+, er4-er6
.Lclh_done:
	mov.b	#1, r0l
	rts
.Lclh_pass:
	sub.b	r0l, r0l
	rts

; ---------------------------------------------------------------------------
; Hook 1 (0x0267a4, jmp): _cx_rx_clar
;   Applies RX clarifier offset iff Clarifier is ON and (effective & 1) == 0.
; ---------------------------------------------------------------------------
_cx_rx_clar:
	btst	#7, @vfo_a_clarifier_flags:24
	beq	.Lcxr_off:8
	mov.w	r0, @-er7
	bsr	cx_effective_mode:16
	btst	#0, r0l
	beq	.Lcxr_apply:8
	mov.w	@er7+, r0
	jmp	@clar_offset_rts:24
.Lcxr_apply:
	mov.w	@er7+, r0
	jmp	@clar_offset_apply:24
.Lcxr_off:
	bclr	#7, @clar_xit_state:24
	jmp	@clar_offset_rts:24

; ---------------------------------------------------------------------------
; Hook 2 (0x0267c4, jmp): _cx_tx_clar
;   Applies TX clarifier offset iff Clarifier is ON and (effective & 3) != 0.
; ---------------------------------------------------------------------------
_cx_tx_clar:
	btst	#7, @vfo_a_clarifier_flags:24
	beq	.Lcxr_off:8
	mov.w	r0, @-er7
	bsr	cx_effective_mode:16
	bne	.Lcxr_apply:8
	mov.w	@er7+, r0
	jmp	@clar_offset_rts:24

; ---------------------------------------------------------------------------
; Hook 3 (0x022c62, jmp): _cx_panel_clar
;   Formats "CLAR RX ", "CLAR TX ", or "CLAR TRX" from effective mode.
;   Clears temporary override bit (preserving bit 6 press_armed) when OFF.
; ---------------------------------------------------------------------------
_cx_panel_clar:
	btst	#7, @vfo_a_clarifier_flags:24
	beq	.Lcxp_off:8
	mov.b	#'C', @er2+
	mov.b	#'L', @er2+
	mov.b	#'A', @er2+
	mov.b	#'R', @er2+
	mov.b	#' ', @er2+
	mov.w	r0, @-er7
	bsr	cx_effective_mode:16
	cmp.b	#1, r0l
	beq	.Lcxp_tx:8
	cmp.b	#2, r0l
	beq	.Lcxp_trx:8
	mov.b	#'R', @er2+
	mov.b	#'X', @er2+
	mov.b	#' ', @er2+
	bra	.Lcxp_tail:8
.Lcxp_tx:
	mov.b	#'T', @er2+
	mov.b	#'X', @er2+
	mov.b	#' ', @er2+
	bra	.Lcxp_tail:8
.Lcxp_trx:
	mov.b	#'T', @er2+
	mov.b	#'R', @er2+
	mov.b	#'X', @er2+
.Lcxp_tail:
	mov.w	@er7+, r0
	jmp	@panel_clar_after_mode:24
.Lcxp_off:
	bclr	#7, @clar_xit_state:24
	jmp	@panel_clar_off:24

	.section .rodata
	.align 2
cx_normal_guards:
	RX_GUARDS_TX_IDLE
	RX_GUARDS_SCREEN_BASE
	RX_GUARD_ENTRY radio_mode_flags, 0x89
	RX_GUARD_ENTRY panel_popup_screen_flags, 0xf0
	RX_GUARD_ENTRY panel_test_mode_flags, 0x08
	RX_GUARD_ENTRY panel_tx_trigger_flags, 0x80
	RX_GUARD_ENTRY scan_status_flags, 0x80
	RX_GUARD_ENTRY atas_active_and_tx_flags, 0x20
	RX_GUARD_END
