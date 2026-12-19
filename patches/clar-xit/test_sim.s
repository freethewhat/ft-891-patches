; H8SX CPU simulator test harness for patches/clar-xit (h8sx_elf_run).
; Exercises entry.s directly against counting stock stubs and checks
; register preservation (er4..er6 across key-bus calls), effective mode
; resolution, RX/TX synth hooks, panel formatting, and guard predicates.

	.h8300sx
	.section .data
	.align 2

	.global clar_xit_state, menu_clar_select, clarifier_flags, vfo_a_clarifier_flags
	.global key_event_flags, wait_display_flags, mox_flags, cw_spot_flags
	.global vfo_temp_and_tx_flags, radio_mode_flags, cw_edit_and_list_flags
	.global scan_status_flags, tuner_active_flags, panel_tx_trigger_flags
	.global panel_popup_screen_flags, panel_list_screen_flags, panel_test_mode_flags
	.global cat_control_flags, panel_special_mode_flags, atas_active_and_tx_flags
	.global tx_rx_seq_state, softkey_saved_slot_idx, io_phdr

clar_xit_state:           .byte 0
menu_clar_select:         .byte 0
clarifier_flags:          .byte 0
vfo_a_clarifier_flags:    .byte 0
key_event_flags:          .byte 0
wait_display_flags:       .byte 0
mox_flags:                .byte 0
cw_spot_flags:            .byte 0
vfo_temp_and_tx_flags:    .byte 0
radio_mode_flags:         .byte 0
cw_edit_and_list_flags:   .byte 0
scan_status_flags:        .byte 0
tuner_active_flags:       .byte 0
panel_tx_trigger_flags:   .byte 0
panel_popup_screen_flags: .byte 0
panel_list_screen_flags:  .byte 0
panel_test_mode_flags:    .byte 0
cat_control_flags:        .byte 0
panel_special_mode_flags: .byte 0
atas_active_and_tx_flags: .byte 0
tx_rx_seq_state:          .byte 0
softkey_saved_slot_idx:   .byte 0
io_phdr:                  .byte 0

; Test-only stub controls and counters
tx_rx_blocked:            .byte 0
empty_mem_channel:        .byte 0
stock_press_cnt:          .byte 0
vfo_dirty_cnt:            .byte 0
aux_close_cnt:            .byte 0
toast_clear_cnt:          .byte 0
softkey_assign_cnt:       .byte 0
softkey_last_id:          .byte 0
long_beep_cnt:            .byte 0
offset_applied_cnt:       .byte 0
offset_rts_cnt:           .byte 0
panel_off_cnt:            .byte 0
panel_after_cnt:          .byte 0
fail_step:                .byte 0
	.align 2
panel_buf:                .space 16

	.section .text
	.align 2
	.global _main
	.global vfo_load_rx, vfo_mark_dirty, panel_popup_aux_close
	.global softkey_assign_and_save, toast_overlay_clear, key_press_dispatch
	.global beep_long_hold_confirm, tx_rx_is_idle_or_rx_check
	.global clar_offset_apply, clar_offset_rts
	.global panel_clar_off, panel_clar_after_mode

; --- Stock stubs ---
vfo_load_rx:
	mov.b	@vfo_a_clarifier_flags:24, r0l
	mov.b	r0l, @clarifier_flags:24
	rts

vfo_mark_dirty:
	mov.b	@vfo_dirty_cnt:24, r0l
	inc.b	r0l
	mov.b	r0l, @vfo_dirty_cnt:24
	rts

panel_popup_aux_close:
	mov.b	@aux_close_cnt:24, r0l
	inc.b	r0l
	mov.b	r0l, @aux_close_cnt:24
	rts

toast_overlay_clear:
	mov.b	@toast_clear_cnt:24, r0l
	inc.b	r0l
	mov.b	r0l, @toast_clear_cnt:24
	rts

softkey_assign_and_save:
	mov.b	r0l, @softkey_last_id:24
	mov.b	@softkey_assign_cnt:24, r0l
	inc.b	r0l
	mov.b	r0l, @softkey_assign_cnt:24
	rts

key_press_dispatch:
	; Deliberately clobber er4..er6 to verify entry.s saves/restores them!
	mov.l	#0xdeadbeef, er4
	mov.l	#0xcafebabe, er5
	mov.l	#0xfeedface, er6
	mov.b	@stock_press_cnt:24, r0l
	inc.b	r0l
	mov.b	r0l, @stock_press_cnt:24
	mov.b	@vfo_a_clarifier_flags:24, r0l
	mov.b	r0l, @clarifier_flags:24
	mov.b	@empty_mem_channel:24, r0l
	bne	.Lkpd_empty:8
	bnot	#7, @clarifier_flags:24
	mov.b	@clarifier_flags:24, r0l
	mov.b	r0l, @vfo_a_clarifier_flags:24
	rts
.Lkpd_empty:
	bset	#0, @key_event_flags:24
	rts

beep_long_hold_confirm:
	mov.b	@long_beep_cnt:24, r0l
	inc.b	r0l
	mov.b	r0l, @long_beep_cnt:24
	rts

tx_rx_is_idle_or_rx_check:
	mov.b	@tx_rx_blocked:24, r0l
	cmp.b	#0, r0l
	rts

clar_offset_apply:
	mov.b	@offset_applied_cnt:24, r1l
	inc.b	r1l
	mov.b	r1l, @offset_applied_cnt:24
	rts

clar_offset_rts:
	mov.b	@offset_rts_cnt:24, r1l
	inc.b	r1l
	mov.b	r1l, @offset_rts_cnt:24
	rts

panel_clar_off:
	mov.b	@panel_off_cnt:24, r0l
	inc.b	r0l
	mov.b	r0l, @panel_off_cnt:24
	rts

panel_clar_after_mode:
	mov.b	@panel_after_cnt:24, r0l
	inc.b	r0l
	mov.b	r0l, @panel_after_cnt:24
	rts

; --- Helper macros ---
	.macro assert_b addr, val
	mov.b	@\addr:24, r0l
	cmp.b	#\val, r0l
	bne	.Lfail:16
	.endm

	.macro step n
	mov.b	#\n, r0h
	mov.b	r0h, @fail_step:24
	.endm

	.macro assert_sentinels
	cmp.l	#0x11223344, er4
	bne	.Lfail:16
	cmp.l	#0x55667788, er5
	bne	.Lfail:16
	cmp.l	#0x99aabbcc, er6
	bne	.Lfail:16
	.endm

	.macro check_panel c5, c6, c7
	mov.l	#panel_buf, er2
	jsr	@_cx_panel_clar:24
	cmp.l	#panel_buf + 8, er2
	bne	.Lfail:16
	mov.b	@panel_buf+0:24, r0l
	cmp.b	#'C', r0l
	bne	.Lfail:16
	mov.b	@panel_buf+4:24, r0l
	cmp.b	#' ', r0l
	bne	.Lfail:16
	mov.b	@panel_buf+5:24, r0l
	cmp.b	#\c5, r0l
	bne	.Lfail:16
	mov.b	@panel_buf+6:24, r0l
	cmp.b	#\c6, r0l
	bne	.Lfail:16
	mov.b	@panel_buf+7:24, r0l
	cmp.b	#\c7, r0l
	bne	.Lfail:16
	.endm

_main:
	mov.l	#0x11223344, er4
	mov.l	#0x55667788, er5
	mov.l	#0x99aabbcc, er6

	; 1) OFF -> press -> panel redraw while OFF keeps press_armed -> short_release -> ON in saved RX
	step 11
	mov.b	#4, r0l
	jsr	@_cx_press:24
	cmp.b	#1, r0l
	bne	.Lfail:16
	assert_b clar_xit_state, 0x40
	assert_sentinels

	; Panel redraw while Clarifier is OFF must jump to panel_clar_off and keep bit 6!
	step 12
	mov.l	#panel_buf, er2
	jsr	@_cx_panel_clar:24
	assert_b panel_off_cnt, 1
	assert_b clar_xit_state, 0x40

	step 13
	mov.b	#4, r0l
	jsr	@_cx_short_release:24
	cmp.b	#1, r0l
	bne	.Lfail:16
	assert_sentinels
	assert_b vfo_a_clarifier_flags, 0x80
	assert_b clar_xit_state, 0x00
	assert_b menu_clar_select, 0x00
	assert_b stock_press_cnt, 1

	; Verify RX applies, TX skips, panel formats "CLAR RX "
	step 14
	mov.w	#0x5a5a, r0
	jsr	@_cx_rx_clar:24
	cmp.w	#0x5a5a, r0
	bne	.Lfail:16
	assert_b offset_applied_cnt, 1
	jsr	@_cx_tx_clar:24
	assert_b offset_rts_cnt, 1
	check_panel 'R', 'X', ' '

	; 2) ON (RX) -> press -> short_release -> OFF
	step 20
	jsr	@_cx_press:24
	cmp.b	#1, r0l
	bne	.Lfail:16
	jsr	@_cx_short_release:24
	cmp.b	#1, r0l
	bne	.Lfail:16
	assert_sentinels
	assert_b vfo_a_clarifier_flags, 0x00

	; 3) OFF -> press -> long_hold -> ON directly in temp TX (0x81), saved 05-18 stays 0
	step 30
	jsr	@_cx_press:24
	cmp.b	#1, r0l
	bne	.Lfail:16
	jsr	@_cx_long_hold:24
	cmp.b	#1, r0l
	bne	.Lfail:16
	assert_sentinels
	assert_b vfo_a_clarifier_flags, 0x80
	assert_b clar_xit_state, 0x81
	assert_b menu_clar_select, 0x00
	assert_b long_beep_cnt, 1
	assert_b key_event_flags, 0x01

	; Verify RX skips, TX applies, panel formats "CLAR TX "
	step 31
	mov.b	#0, r0l
	mov.b	r0l, @offset_applied_cnt:24
	mov.b	r0l, @offset_rts_cnt:24
	jsr	@_cx_rx_clar:24
	assert_b offset_rts_cnt, 1
	assert_b offset_applied_cnt, 0
	jsr	@_cx_tx_clar:24
	assert_b offset_applied_cnt, 1
	check_panel 'T', 'X', ' '

	; 4) ON (temp TX) -> press -> long_hold -> toggles back to RX (matches saved 0 -> state 0x00)
	step 40
	sub.b	r0l, r0l
	mov.b	r0l, @key_event_flags:24
	jsr	@_cx_press:24
	cmp.b	#1, r0l
	bne	.Lfail:16
	assert_b clar_xit_state, 0xc1
	jsr	@_cx_long_hold:24
	cmp.b	#1, r0l
	bne	.Lfail:16
	assert_sentinels
	assert_b vfo_a_clarifier_flags, 0x80
	assert_b clar_xit_state, 0x00
	assert_b vfo_dirty_cnt, 1
	assert_b softkey_saved_slot_idx, 3
	assert_b softkey_last_id, 0x2b
	assert_b long_beep_cnt, 2
	assert_b key_event_flags, 0x01
	assert_b panel_tx_trigger_flags, 0x01
	check_panel 'R', 'X', ' '

	; 5) ON (RX) -> press -> long_hold -> toggles to temp TX (0x81)
	step 50
	jsr	@_cx_press:24
	jsr	@_cx_long_hold:24
	assert_b clar_xit_state, 0x81
	check_panel 'T', 'X', ' '

	; 6) TX trips mid-hold -> short_release blocked without clearing active TX override!
	step 60
	jsr	@_cx_press:24
	assert_b clar_xit_state, 0xc1
	mov.b	#0x80, r0l
	mov.b	r0l, @wait_display_flags:24
	jsr	@_cx_short_release:24
	cmp.b	#1, r0l
	bne	.Lfail:16
	assert_b clar_xit_state, 0x81
	assert_b vfo_a_clarifier_flags, 0x80
	sub.b	r0l, r0l
	mov.b	r0l, @wait_display_flags:24

	; 7) Menu open -> press returns 0 (instant stock pass-through)
	step 70
	mov.b	#0x08, r0l
	mov.b	r0l, @radio_mode_flags:24
	jsr	@_cx_press:24
	cmp.b	#0, r0l
	bne	.Lfail:16
	sub.b	r0l, r0l
	mov.b	r0l, @radio_mode_flags:24

	; 8) External Clarifier OFF -> panel hook clears bit 7 override
	step 80
	sub.b	r0l, r0l
	mov.b	r0l, @vfo_a_clarifier_flags:24
	mov.l	#panel_buf, er2
	jsr	@_cx_panel_clar:24
	assert_b clar_xit_state, 0x01

	; 9) Saved TRX (2) -> ON renders "CLAR TRX", both RX and TX apply
	step 90
	mov.b	#2, r0l
	mov.b	r0l, @menu_clar_select:24
	mov.b	#0x80, r0l
	mov.b	r0l, @vfo_a_clarifier_flags:24
	sub.b	r0l, r0l
	mov.b	r0l, @offset_applied_cnt:24
	jsr	@_cx_rx_clar:24
	jsr	@_cx_tx_clar:24
	assert_b offset_applied_cnt, 2
	check_panel 'T', 'R', 'X'

	; 10) Empty memory channel abort on OFF -> long_hold clears override & skips confirm beep
	step 100
	sub.b	r0l, r0l
	mov.b	r0l, @vfo_a_clarifier_flags:24
	mov.b	r0l, @menu_clar_select:24
	mov.b	r0l, @long_beep_cnt:24
	mov.b	#1, r0l
	mov.b	r0l, @empty_mem_channel:24
	jsr	@_cx_press:24
	jsr	@_cx_long_hold:24
	assert_b vfo_a_clarifier_flags, 0x00
	assert_b clar_xit_state, 0x00
	assert_b long_beep_cnt, 0

	; Exit 0 (success)
	sub.b	r0l, r0l
	rts

.Lfail:
	mov.b	@fail_step:24, r0l
	rts
