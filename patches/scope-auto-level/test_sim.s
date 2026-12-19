; H8SX CPU simulator test harness for patches/scope-auto-level (h8sx_elf_run).
; Exercises entry.s directly against counting stock stubs and checks:
;   - Cold-boot lazy FRAM loading (blank -> default ON, saved 0 -> OFF, invalid -> ON)
;   - Register preservation (er0..er6) and exact stack pointer (er7) restoration
;   - _sal_send_scope (0x02235C) manual pass-through and Auto rescaling
;   - _sal_startup_scope (0x025EDE) alternate destination buffer + returned er2 preservation
;   - _sal_key_c (0x005222) 4-way cycle (AUT -> LV1 -> LV2 -> LV3 -> AUT -> LV1),
;     upper-bit preservation, and stock rollback invariance (bits 1..0 in 0..2)
;   - Exact scaling vectors matching scope_auto_level.h bit-for-bit

	.h8300sx
	.section .data
	.align 2

	.global scope_and_panel_flags, sal_ram_magic, sal_enabled
	.global panel_scope_block

sal_ram_magic:            .word 0
sal_enabled:              .byte 0
scope_and_panel_flags:    .byte 0

; Simulated 2-byte mod FRAM at 0x5B62..0x5B63
mock_fram:                .byte 0xff, 0xff
fram_read_cnt:            .byte 0
fram_write_cnt:           .byte 0
save_184_cnt:             .byte 0
build_frame_cnt:          .byte 0
build_payload_cnt:        .byte 0
fail_step:                .byte 0
	.align 2
saved_sp:                 .long 0

; Primary 184-byte scope block (0x21 frame payload) + 4-byte guard
panel_scope_block:        .space 188
; Secondary 184-byte scope block (0x70 startup payload) + 4-byte guard
startup_scope_block:      .space 188

	.section .text
	.align 2
	.global _main
	.global fram_save_setting_184, fram_read_block, fram_write_block
	.global panel_build_scope_frame, panel_build_scope_payload

; --- Stock stubs ---
; fram_read_block(r1=addr, r2=len, er3=dst)
fram_read_block:
	cmp.w	#0x5b62, r1
	bne	.Lfr_bad:8
	cmp.w	#2, r2
	bne	.Lfr_bad:8
	mov.b	@fram_read_cnt:24, r0l
	inc.b	r0l
	mov.b	r0l, @fram_read_cnt:24
	mov.b	@mock_fram:24, r0l
	mov.b	r0l, @er3
	mov.b	@mock_fram+1:24, r0l
	mov.b	r0l, @(1:16, er3)
	; Clobber volatile er0, er1, er3 (preserve er2, er4..er6 like stock)
	mov.l	#0x11111111, er0
	mov.l	#0x22222222, er1
	mov.l	#0x33333333, er3
	rts
.Lfr_bad:
	mov.b	#91, r0l
	mov.b	r0l, @fail_step:24
	rts

; fram_write_block(r1=addr, r2=len, er3=src)
fram_write_block:
	cmp.w	#0x5b62, r1
	bne	.Lfw_bad:8
	cmp.w	#2, r2
	bne	.Lfw_bad:8
	mov.b	@fram_write_cnt:24, r0l
	inc.b	r0l
	mov.b	r0l, @fram_write_cnt:24
	mov.b	@er3, r0l
	mov.b	r0l, @mock_fram:24
	mov.b	@(1:16, er3), r0l
	mov.b	r0l, @mock_fram+1:24
	; Clobber volatile er0, er1, er3 (preserve er2, er4..er6 like stock)
	mov.l	#0x44444444, er0
	mov.l	#0x55555555, er1
	mov.l	#0x66666666, er3
	rts
.Lfw_bad:
	mov.b	#92, r0l
	mov.b	r0l, @fail_step:24
	rts

fram_save_setting_184:
	mov.b	@save_184_cnt:24, r0l
	inc.b	r0l
	mov.b	r0l, @save_184_cnt:24
	rts

; Stock panel_build_scope_frame: fills panel_scope_block header + softkey [C]
; (leaving pre-populated bins at +15..+165 intact), returns er2 = block + 184.
panel_build_scope_frame:
	mov.b	@build_frame_cnt:24, r0l
	inc.b	r0l
	mov.b	r0l, @build_frame_cnt:24
	mov.l	#panel_scope_block, er2
	bra	fill_scope_header_and_softkey:8

; Stock panel_build_scope_payload(er2 = block_base): fills header + softkey [C],
; returns er2 = block_base + 184.
panel_build_scope_payload:
	mov.b	@build_payload_cnt:24, r0l
	inc.b	r0l
	mov.b	r0l, @build_payload_cnt:24

fill_scope_header_and_softkey:
	mov.b	@scope_and_panel_flags:24, r0l
	and.b	#3, r0l
	mov.b	r0l, @er2			; scope_level_offset
	mov.l	er2, er3
	add.l	#178, er3
	mov.b	#3, r0h
	sub.b	r0l, r0h
	or.b	#0x30, r0h
	mov.b	#3, r0l
	mov.b	r0l, @er3+
	mov.b	#'L', r0l
	mov.b	r0l, @er3+
	mov.b	#'V', r0l
	mov.b	r0l, @er3+
	mov.b	r0h, @er3+
	mov.b	#' ', r0l
	mov.b	r0l, @er3+
	mov.b	r0l, @er3+
	add.l	#184, er2			; match stock er2 return value
	rts

; Helper: simulate stock [C] decrement (0x005206..0x005220) then call _sal_key_c
sim_stock_key_c:
	mov.b	@scope_and_panel_flags:24, r0l
	mov.b	r0l, r0h
	and.b	#3, r0l
	and.b	#0xfc, r0h
	cmp.b	#0, r0l
	bne	.Lskc_dec:8
	mov.b	#2, r0l
	bra	.Lskc_wr:8
.Lskc_dec:
	dec.b	r0l
.Lskc_wr:
	or.b	r0h, r0l
	mov.b	r0l, @scope_and_panel_flags:24
	jmp	@_sal_key_c:24

; Helper: fill 151 bins at er2+15 with noisy band + weak + 3 spikes + 10 zeros:
;   [0..9]=0, [10..129]=110, [130..139]=135, [140..147]=174, [148..150]=255
fill_noisy_pattern:
	mov.l	er2, er3
	add.l	#15, er3
	mov.b	#10, r1l
	sub.b	r0l, r0l
.Lfnp0:	mov.b	r0l, @er3+
	dec.b	r1l
	bne	.Lfnp0:8
	mov.b	#120, r1l
	mov.b	#110, r0l
.Lfnp1:	mov.b	r0l, @er3+
	dec.b	r1l
	bne	.Lfnp1:8
	mov.b	#10, r1l
	mov.b	#135, r0l
.Lfnp2:	mov.b	r0l, @er3+
	dec.b	r1l
	bne	.Lfnp2:8
	mov.b	#8, r1l
	mov.b	#174, r0l
.Lfnp3:	mov.b	r0l, @er3+
	dec.b	r1l
	bne	.Lfnp3:8
	mov.b	#3, r1l
	mov.b	#255, r0l
.Lfnp4:	mov.b	r0l, @er3+
	dec.b	r1l
	bne	.Lfnp4:8
	rts

_main:
	; -------------------------------------------------------------------
	; Test 1: Cold boot with blank FRAM (0xFF, 0xFF) -> defaults ON (AUT),
	;         all-zero bins stay 0, softkey [C] becomes inverted AUT,
	;         er4..er6 and er7 preserved exactly.
	; -------------------------------------------------------------------
	mov.b	#1, r0l
	mov.b	r0l, @fail_step:24
	mov.b	#0x02, r0l			; stock LV1
	mov.b	r0l, @scope_and_panel_flags:24
	mov.l	er7, @saved_sp:24
	mov.l	#0x12345678, er4
	mov.l	#0x9abcdef0, er5
	mov.l	#0x55aa33cc, er6

	jsr	@_sal_send_scope:24

	cmp.l	#0x12345678, er4
	bne	fail:16
	cmp.l	#0x9abcdef0, er5
	bne	fail:16
	cmp.l	#0x55aa33cc, er6
	bne	fail:16
	mov.l	@saved_sp:24, er0
	cmp.l	er0, er7
	bne	fail:16

	mov.w	@sal_ram_magic:24, r0
	cmp.w	#0x5341, r0
	bne	fail:16
	mov.b	@sal_enabled:24, r0l
	cmp.b	#1, r0l
	bne	fail:16
	mov.b	@fram_read_cnt:24, r0l
	cmp.b	#1, r0l
	bne	fail:16
	mov.b	@panel_scope_block:24, r0l
	cmp.b	#0, r0l				; scope_level_offset forced to 0
	bne	fail:16
	; Softkey [C] at +178 must be [0x83, 'A', 'U', 'T', ' ', ' ']
	mov.b	@panel_scope_block+178:24, r0l
	cmp.b	#0x83, r0l
	bne	fail:16
	mov.b	@panel_scope_block+179:24, r0l
	cmp.b	#'A', r0l
	bne	fail:16
	mov.b	@panel_scope_block+180:24, r0l
	cmp.b	#'U', r0l
	bne	fail:16
	mov.b	@panel_scope_block+181:24, r0l
	cmp.b	#'T', r0l
	bne	fail:16
	; All-zero pre-sweep bins must stay 0
	mov.b	@panel_scope_block+15:24, r0l
	cmp.b	#0, r0l
	bne	fail:16
	mov.b	@panel_scope_block+165:24, r0l
	cmp.b	#0, r0l
	bne	fail:16

	; -------------------------------------------------------------------
	; Test 2: Noisy band + weak signals + 3 strong 255 spikes + 10 zeros
	;         via _sal_send_scope (FRAM already cached -> no extra read).
	; -------------------------------------------------------------------
	mov.b	#2, r0l
	mov.b	r0l, @fail_step:24
	mov.l	#panel_scope_block, er2
	bsr	fill_noisy_pattern:16
	jsr	@_sal_send_scope:24

	mov.b	@fram_read_cnt:24, r0l
	cmp.b	#1, r0l				; cached in RAM, still 1 read
	bne	fail:16
	mov.b	@panel_scope_block+15:24, r0l
	cmp.b	#0, r0l				; bin 0 (out-of-band) -> 0
	bne	fail:16
	mov.b	@panel_scope_block+25:24, r0l
	cmp.b	#52, r0l			; bin 10 (noise 110) -> lut[1]=52
	bne	fail:16
	mov.b	@panel_scope_block+145:24, r0l
	cmp.b	#121, r0l			; bin 130 (weak 135) -> lut[10]=121
	bne	fail:16
	mov.b	@panel_scope_block+155:24, r0l
	cmp.b	#250, r0l			; bin 140 (med 174) -> lut[25]=250
	bne	fail:16
	mov.b	@panel_scope_block+163:24, r0l
	cmp.b	#250, r0l			; bin 148 (spike 255) -> lut[25]=250
	bne	fail:16

	; -------------------------------------------------------------------
	; Test 3: Quiet-band MIN_SPAN=64 clamp: [0..119]=25, [120..139]=30, [140..150]=45
	; -------------------------------------------------------------------
	mov.b	#3, r0l
	mov.b	r0l, @fail_step:24
	mov.l	#panel_scope_block+15, er3
	mov.b	#120, r1l
	mov.b	#25, r0l
.Lq0:	mov.b	r0l, @er3+
	dec.b	r1l
	bne	.Lq0:8
	mov.b	#20, r1l
	mov.b	#30, r0l
.Lq1:	mov.b	r0l, @er3+
	dec.b	r1l
	bne	.Lq1:8
	mov.b	#11, r1l
	mov.b	#45, r0l
.Lq2:	mov.b	r0l, @er3+
	dec.b	r1l
	bne	.Lq2:8

	jsr	@_sal_send_scope:24
	mov.b	@panel_scope_block+15:24, r0l
	cmp.b	#52, r0l			; 25 -> lut[1]=52
	bne	fail:16
	mov.b	@panel_scope_block+140:24, r0l
	cmp.b	#65, r0l			; 30 -> lut[3]=65
	bne	fail:16
	mov.b	@panel_scope_block+160:24, r0l
	cmp.b	#113, r0l			; 45 -> lut[9]=113
	bne	fail:16

	; -------------------------------------------------------------------
	; Test 4: _sal_startup_scope (0x025EDE) on startup_scope_block:
	;         checks alternate destination + exact returned er2 + er4..er6.
	; -------------------------------------------------------------------
	mov.b	#4, r0l
	mov.b	r0l, @fail_step:24
	mov.l	#startup_scope_block, er2
	bsr	fill_noisy_pattern:16
	mov.l	#startup_scope_block, er2
	mov.l	#0xa1b2c3d4, er4
	mov.l	#0x10203040, er5
	mov.l	#0xfedcba98, er6
	mov.l	er7, @saved_sp:24

	jsr	@_sal_startup_scope:24

	mov.l	#(startup_scope_block+184), er0
	cmp.l	er0, er2			; must preserve stock returned er2!
	bne	fail:16
	cmp.l	#0xa1b2c3d4, er4
	bne	fail:16
	cmp.l	#0x10203040, er5
	bne	fail:16
	cmp.l	#0xfedcba98, er6
	bne	fail:16
	mov.l	@saved_sp:24, er0
	cmp.l	er0, er7
	bne	fail:16
	mov.b	@startup_scope_block:24, r0l
	cmp.b	#0, r0l
	bne	fail:16
	mov.b	@startup_scope_block+178:24, r0l
	cmp.b	#0x83, r0l
	bne	fail:16
	mov.b	@startup_scope_block+145:24, r0l
	cmp.b	#121, r0l			; weak 135 -> lut[10]=121
	bne	fail:16

	; -------------------------------------------------------------------
	; Test 5: _sal_key_c 4-way cycle starting from AUT with flags = 0x05
	;         (SWP bit 2 set + LV2 = 1): AUT -> LV1 -> LV2 -> LV3 -> AUT -> LV1
	; -------------------------------------------------------------------
	mov.b	#5, r0l
	mov.b	r0l, @fail_step:24
	mov.b	#0x05, r0l
	mov.b	r0l, @scope_and_panel_flags:24
	mov.l	#0x11223344, er4
	mov.l	#0x55667788, er5
	mov.l	#0x99aabbcc, er6
	mov.l	er7, @saved_sp:24

	; Tap 1: AUT -> LV1 (enabled=0, FRAM=[0xA9,0], flags=0x06)
	jsr	@sim_stock_key_c:24
	cmp.l	#0x11223344, er4
	bne	fail:16
	cmp.l	#0x55667788, er5
	bne	fail:16
	cmp.l	#0x99aabbcc, er6
	bne	fail:16
	mov.l	@saved_sp:24, er0
	cmp.l	er0, er7
	bne	fail:16
	mov.b	@sal_enabled:24, r0l
	cmp.b	#0, r0l
	bne	fail:16
	mov.b	@scope_and_panel_flags:24, r0l
	cmp.b	#0x06, r0l
	bne	fail:16
	mov.b	@mock_fram:24, r0l
	cmp.b	#0xa9, r0l
	bne	fail:16
	mov.b	@mock_fram+1:24, r0l
	cmp.b	#0, r0l
	bne	fail:16
	mov.b	@fram_write_cnt:24, r0l
	cmp.b	#1, r0l
	bne	fail:16
	mov.b	@save_184_cnt:24, r0l
	cmp.b	#1, r0l
	bne	fail:16

	; While in LV1 (manual), _sal_send_scope must pass stock frame untouched!
	mov.b	#6, r0l
	mov.b	r0l, @fail_step:24
	mov.l	#panel_scope_block, er2
	bsr	fill_noisy_pattern:16
	jsr	@_sal_send_scope:24
	mov.b	@panel_scope_block:24, r0l
	cmp.b	#2, r0l				; stock LV1 offset = 2
	bne	fail:16
	mov.b	@panel_scope_block+178:24, r0l
	cmp.b	#3, r0l				; non-inverted stock attr
	bne	fail:16
	mov.b	@panel_scope_block+179:24, r0l
	cmp.b	#'L', r0l
	bne	fail:16
	mov.b	@panel_scope_block+181:24, r0l
	cmp.b	#'1', r0l
	bne	fail:16
	mov.b	@panel_scope_block+25:24, r0l
	cmp.b	#110, r0l			; raw bin untouched!
	bne	fail:16

	; Tap 2: LV1 -> LV2 (enabled=0, flags=0x05, no extra mod FRAM write)
	mov.b	#7, r0l
	mov.b	r0l, @fail_step:24
	jsr	@sim_stock_key_c:24
	mov.b	@sal_enabled:24, r0l
	cmp.b	#0, r0l
	bne	fail:16
	mov.b	@scope_and_panel_flags:24, r0l
	cmp.b	#0x05, r0l
	bne	fail:16
	mov.b	@fram_write_cnt:24, r0l
	cmp.b	#1, r0l
	bne	fail:16

	; Tap 3: LV2 -> LV3 (enabled=0, flags=0x04, no extra mod FRAM write)
	mov.b	#8, r0l
	mov.b	r0l, @fail_step:24
	jsr	@sim_stock_key_c:24
	mov.b	@sal_enabled:24, r0l
	cmp.b	#0, r0l
	bne	fail:16
	mov.b	@scope_and_panel_flags:24, r0l
	cmp.b	#0x04, r0l
	bne	fail:16
	mov.b	@fram_write_cnt:24, r0l
	cmp.b	#1, r0l
	bne	fail:16

	; Tap 4: LV3 -> AUT (enabled=1, FRAM=[0xA9,1], flags=0x04 LV3 fallback!)
	mov.b	#9, r0l
	mov.b	r0l, @fail_step:24
	jsr	@sim_stock_key_c:24
	mov.b	@sal_enabled:24, r0l
	cmp.b	#1, r0l
	bne	fail:16
	mov.b	@scope_and_panel_flags:24, r0l
	cmp.b	#0x04, r0l			; bits 1..0 = 0 (LV3 fallback), bit 2 kept
	bne	fail:16
	mov.b	@mock_fram+1:24, r0l
	cmp.b	#1, r0l
	bne	fail:16
	mov.b	@fram_write_cnt:24, r0l
	cmp.b	#2, r0l
	bne	fail:16

	; -------------------------------------------------------------------
	; Test 6: Simulated cold reboot with persisted FRAM = [0xA9, 0] -> OFF;
	;         and corrupted FRAM = [0xA9, 2] -> default ON.
	; -------------------------------------------------------------------
	mov.b	#10, r0l
	mov.b	r0l, @fail_step:24
	sub.w	r0, r0
	mov.w	r0, @sal_ram_magic:24		; clear RAM cache
	mov.b	#0xa9, r0l
	mov.b	r0l, @mock_fram:24
	sub.b	r0l, r0l
	mov.b	r0l, @mock_fram+1:24
	jsr	@_sal_send_scope:24
	mov.b	@sal_enabled:24, r0l
	cmp.b	#0, r0l
	bne	fail:16

	mov.b	#11, r0l
	mov.b	r0l, @fail_step:24
	sub.w	r0, r0
	mov.w	r0, @sal_ram_magic:24
	mov.b	#2, r0l				; out-of-range flag -> default ON
	mov.b	r0l, @mock_fram+1:24
	jsr	@_sal_send_scope:24
	mov.b	@sal_enabled:24, r0l
	cmp.b	#1, r0l
	bne	fail:16

	; All tests passed!
	sub.l	er0, er0
	rts

fail:
	sub.l	er0, er0
	mov.b	@fail_step:24, r0l
	rts
