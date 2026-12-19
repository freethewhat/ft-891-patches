; H8SX CPU simulator test harness for patches/us-60m-vfo/entry.s
	.h8300sx
	.section .bss
	.align 2
	.global jumper_config_lo, region_band_config_flags, band_step_flags
	.global vfo_temp_and_tx_flags, radio_mode_flags, panel_test_mode_flags
	.global operating_mode, active_vfo_freq_hz, vfo_a_mode, vfo_a_clarifier_flags
	.global vfo_a_freq_hz, vfo_b_mode, vfo_b_freq_hz, synth_tx_effective_hz
	.global vfo_direct_freq_hz_buf, vfo_memory_mode_flags, proc_eq_and_split_flags
	.global menu_clar_select, active_mem_ch
	.global clar_xit_marker, clar_xit_state

jumper_config_lo:		.space 1
region_band_config_flags:	.space 1
band_step_flags:		.space 1
vfo_temp_and_tx_flags:		.space 1
radio_mode_flags:		.space 1
panel_test_mode_flags:		.space 1
operating_mode:			.space 1
vfo_a_mode:			.space 1
vfo_a_clarifier_flags:		.space 1
vfo_b_mode:			.space 1
vfo_memory_mode_flags:		.space 1
proc_eq_and_split_flags:	.space 1
menu_clar_select:		.space 1
active_mem_ch:			.space 1
clar_xit_state:			.space 1
mock_stock_allow:		.space 1
mock_stock_calls:		.space 1
	.align 4
active_vfo_freq_hz:		.space 4
vfo_a_freq_hz:			.space 4
vfo_b_freq_hz:			.space 4
synth_tx_effective_hz:		.space 4
vfo_direct_freq_hz_buf:		.space 4
clar_xit_marker:		.space 4
	.align 4
	.space 256
stack_top:

	.text
	.align 2
	.global _main, vfo_check_tx_freq_allowed, tx_power_clamp_passthrough
	.global clar_xit_effective_mode

vfo_check_tx_freq_allowed:
	mov.b	@mock_stock_calls:24, r0l
	inc.b	r0l
	mov.b	r0l, @mock_stock_calls:24
	mov.b	@mock_stock_allow:24, r0l
	bne	.Lmock_allow
	andc	#0xfe, ccr
	rts
.Lmock_allow:
	orc	#0x01, ccr
	rts

tx_power_clamp_passthrough:
	rts

clar_xit_effective_mode:
	mov.b	@clar_xit_state:24, r0l
	btst	#7, r0l
	bne	.Lcxem_ovr
	mov.b	@menu_clar_select:24, r0l
.Lcxem_ovr:
	and.b	#0x03, r0l
	rts

reset_us_vfo:
	mov.b	#0x18, r0l
	mov.b	r0l, @jumper_config_lo:24
	mov.b	#0xa0, r0l
	mov.b	r0l, @region_band_config_flags:24
	sub.b	r0l, r0l
	mov.b	r0l, @band_step_flags:24
	mov.b	r0l, @vfo_temp_and_tx_flags:24
	mov.b	r0l, @radio_mode_flags:24
	mov.b	r0l, @panel_test_mode_flags:24
	mov.b	r0l, @vfo_a_clarifier_flags:24
	mov.b	r0l, @proc_eq_and_split_flags:24
	mov.b	r0l, @menu_clar_select:24
	mov.b	r0l, @active_mem_ch:24
	mov.b	r0l, @clar_xit_state:24
	mov.b	r0l, @mock_stock_allow:24
	mov.l	#0xffffffff, er0
	mov.l	er0, @clar_xit_marker:24
	mov.b	#0x80, r0l
	mov.b	r0l, @vfo_memory_mode_flags:24
	rts

fail:
	rts

_main:

	; --- Test 1: CW-U inside guarded sub-band (5351.8, 5358.5, 5366.2) ---
	bsr	reset_us_vfo:16
	mov.b	#2, r0l
	mov.b	r0l, @operating_mode:24
	mov.b	r0l, @vfo_a_mode:24
	mov.l	#5351800, er0
	mov.l	er0, @active_vfo_freq_hz:24
	mov.l	er0, @vfo_a_freq_hz:24
	mov.l	er0, @synth_tx_effective_hz:24
	mov.l	#0x11223344, er4
	mov.l	#0x55667788, er5
	mov.l	#0x99aabbcc, er6
	jsr	@_us60m_check_tx:24
	bcc	.Lfail1
	cmp.l	#0x11223344, er4
	bne	.Lfail1
	cmp.l	#0x55667788, er5
	bne	.Lfail1
	cmp.l	#0x99aabbcc, er6
	bne	.Lfail1

	; Badge on 5351.8 CW-U -> 60M / 9W
	sub.b	r0l, r0l
	jsr	@_us60m_badge:24
	cmp.l	#0xc036304d, er0
	bne	.Lfail1
	cmp.l	#0xe0395720, er1
	bne	.Lfail1
	cmp.l	#0xe0395720, er2
	bne	.Lfail1
	cmp.l	#0x11223344, er4
	bne	.Lfail1
	cmp.l	#0x55667788, er5
	bne	.Lfail1
	cmp.l	#0x99aabbcc, er6
	bne	.Lfail1

	; Power cap: 50 W -> 9 W, 6 W -> 6 W
	mov.b	#50, r0l
	jsr	@_us60m_power_cap:24
	cmp.b	#9, r0l
	bne	.Lfail1
	mov.b	#6, r0l
	jsr	@_us60m_power_cap:24
	cmp.b	#6, r0l
	bne	.Lfail1
	bra	.Lt2
.Lfail1:
	mov.l	#1, er0
	bra	fail:16

	; --- Test 2: CW guard boundaries (5351.799 denied, 5366.201 denied) ---
.Lt2:
	mov.l	#5351799, er0
	mov.l	er0, @active_vfo_freq_hz:24
	mov.l	er0, @vfo_a_freq_hz:24
	jsr	@_us60m_check_tx:24
	bcs	.Lfail2
	sub.b	r0l, r0l
	jsr	@_us60m_badge:24
	mov.l	er0, er0
	bne	.Lfail2

	mov.l	#5366201, er0
	mov.l	er0, @active_vfo_freq_hz:24
	mov.l	er0, @vfo_a_freq_hz:24
	jsr	@_us60m_check_tx:24
	bcs	.Lfail2
	sub.b	r0l, r0l
	jsr	@_us60m_badge:24
	mov.l	er0, er0
	bne	.Lfail2
	bra	.Lt3
.Lfail2:
	mov.l	#2, er0
	bra	fail:16

	; --- Test 3: Discrete channels CW (Ch1..Ch5) & USB/DATA-U (Ch1..Ch5) ---
.Lt3:
	bsr	reset_us_vfo:16
	mov.b	#3, r0l				; CW-L
	mov.b	r0l, @operating_mode:24
	mov.b	r0l, @vfo_a_mode:24
	mov.l	#5332000, er0
	mov.l	er0, @active_vfo_freq_hz:24
	mov.l	er0, @vfo_a_freq_hz:24
	mov.l	er0, @synth_tx_effective_hz:24
	jsr	@_us60m_check_tx:24
	bcc	.Lfail3
	mov.b	#100, r0l
	jsr	@_us60m_power_cap:24
	cmp.b	#100, r0l			; Ch 1 keeps 100 W
	bne	.Lfail3
	sub.b	r0l, r0l
	jsr	@_us60m_badge:24
	cmp.l	#0xc036304d, er0
	bne	.Lfail3
	cmp.l	#0xc0434831, er1		; CH1
	bne	.Lfail3

	; USB Ch 4 (5371.5 kHz) -> allowed, 100 W, CH4
	mov.b	#1, r0l
	mov.b	r0l, @operating_mode:24
	mov.b	r0l, @vfo_a_mode:24
	mov.l	#5371500, er0
	mov.l	er0, @active_vfo_freq_hz:24
	mov.l	er0, @vfo_a_freq_hz:24
	mov.l	er0, @synth_tx_effective_hz:24
	jsr	@_us60m_check_tx:24
	bcc	.Lfail3
	sub.b	r0l, r0l
	jsr	@_us60m_badge:24
	cmp.l	#0xc0434834, er1		; CH4
	bne	.Lfail3

	; DATA-U sub-band upper edge 5363.5 allowed, 5363.501 denied
	mov.b	#9, r0l
	mov.b	r0l, @operating_mode:24
	mov.b	r0l, @vfo_a_mode:24
	mov.l	#5363500, er0
	mov.l	er0, @active_vfo_freq_hz:24
	mov.l	er0, @vfo_a_freq_hz:24
	mov.l	er0, @synth_tx_effective_hz:24
	jsr	@_us60m_check_tx:24
	bcc	.Lfail3
	mov.b	#50, r0l
	jsr	@_us60m_power_cap:24
	cmp.b	#9, r0l
	bne	.Lfail3
	mov.l	#5363501, er0
	mov.l	er0, @active_vfo_freq_hz:24
	mov.l	er0, @vfo_a_freq_hz:24
	jsr	@_us60m_check_tx:24
	bcs	.Lfail3
	bra	.Lt4
.Lfail3:
	mov.l	#3, er0
	bra	fail:16

	; --- Test 4: Disallowed modes, SPLIT, RIT vs XIT, CW AUTO, non-US ---
.Lt4:
	bsr	reset_us_vfo:16
	mov.l	#5358500, er0
	mov.l	er0, @active_vfo_freq_hz:24
	mov.l	er0, @vfo_a_freq_hz:24
	mov.l	er0, @synth_tx_effective_hz:24

	; LSB(0), AM(4), FM(5), DATA-L(8) denied
	mov.b	#0, r0l
	mov.b	r0l, @operating_mode:24
	jsr	@_us60m_check_tx:24
	bcs	.Lfail4
	mov.b	#4, r0l
	mov.b	r0l, @operating_mode:24
	jsr	@_us60m_check_tx:24
	bcs	.Lfail4
	mov.b	#5, r0l
	mov.b	r0l, @operating_mode:24
	jsr	@_us60m_check_tx:24
	bcs	.Lfail4
	mov.b	#8, r0l
	mov.b	r0l, @operating_mode:24
	jsr	@_us60m_check_tx:24
	bcs	.Lfail4

	; RIT allowed, XIT denied
	mov.b	#2, r0l
	mov.b	r0l, @operating_mode:24
	mov.b	r0l, @vfo_a_mode:24
	mov.b	#0x80, r0l
	mov.b	r0l, @vfo_a_clarifier_flags:24
	sub.b	r0l, r0l
	mov.b	r0l, @menu_clar_select:24	; RX CLAR (RIT)
	jsr	@_us60m_check_tx:24
	bcc	.Lfail4
	mov.b	#1, r0l
	mov.b	r0l, @menu_clar_select:24	; TX CLAR (XIT)
	jsr	@_us60m_check_tx:24
	bcs	.Lfail4

	; clar-xit CXT1 temporary XIT denied even when saved menu_clar_select=RX
	sub.b	r0l, r0l
	mov.b	r0l, @menu_clar_select:24
	mov.l	#0x43585431, er0
	mov.l	er0, @clar_xit_marker:24
	mov.b	#0x81, r0l			; temp TX (XIT)
	mov.b	r0l, @clar_xit_state:24
	jsr	@_us60m_check_tx:24
	bcs	.Lfail4
	mov.b	#0x80, r0l			; temp RX (RIT) allowed even if menu=TX
	mov.b	r0l, @clar_xit_state:24
	mov.b	#1, r0l
	mov.b	r0l, @menu_clar_select:24
	jsr	@_us60m_check_tx:24
	bcc	.Lfail4
	sub.b	r0l, r0l
	mov.b	r0l, @clar_xit_state:24
	mov.b	r0l, @menu_clar_select:24
	mov.l	#0xffffffff, er0
	mov.l	er0, @clar_xit_marker:24

	; CW AUTO MODE denied
	sub.b	r0l, r0l
	mov.b	r0l, @vfo_a_clarifier_flags:24
	mov.b	#0x20, r0l
	mov.b	r0l, @vfo_temp_and_tx_flags:24
	jsr	@_us60m_check_tx:24
	bcs	.Lfail4

	; MARS jumper denied for TX and power cap
	sub.b	r0l, r0l
	mov.b	r0l, @vfo_temp_and_tx_flags:24
	mov.b	#0x40, r0l
	mov.b	r0l, @jumper_config_lo:24
	jsr	@_us60m_check_tx:24
	bcs	.Lfail4
	mov.b	#50, r0l
	jsr	@_us60m_power_cap:24
	cmp.b	#50, r0l
	bne	.Lfail4
	bra	.Lt5
.Lfail4:
	mov.l	#4, er0
	bra	fail:16

	; --- Test 5: M-503 / M-508 memory badge + 9 W cap; M-501 no badge / full pwr ---
.Lt5:
	bsr	reset_us_vfo:16
	mov.b	#0x40, r0l			; plain Memory mode
	mov.b	r0l, @vfo_memory_mode_flags:24
	mov.b	#0x77, r0l			; M-503
	mov.b	r0l, @active_mem_ch:24
	mov.l	#5357000, er0
	mov.l	er0, @synth_tx_effective_hz:24
	sub.b	r0l, r0l
	jsr	@_us60m_badge:24
	cmp.l	#0xc036304d, er0
	bne	.Lfail5
	cmp.l	#0xe0395720, er1
	bne	.Lfail5
	mov.b	#50, r0l
	jsr	@_us60m_power_cap:24
	cmp.b	#9, r0l
	bne	.Lfail5

	; M-501 (5330.5 kHz) -> no badge, full 100 W
	mov.b	#0x75, r0l
	mov.b	r0l, @active_mem_ch:24
	mov.l	#5330500, er0
	mov.l	er0, @synth_tx_effective_hz:24
	sub.b	r0l, r0l
	jsr	@_us60m_badge:24
	mov.l	er0, er0
	bne	.Lfail5
	mov.b	#100, r0l
	jsr	@_us60m_power_cap:24
	cmp.b	#100, r0l
	bne	.Lfail5

	; Service Alignment Mode -> never clamp power, no badge
	mov.b	#0x80, r0l
	mov.b	r0l, @radio_mode_flags:24
	mov.l	#5358500, er0
	mov.l	er0, @synth_tx_effective_hz:24
	mov.b	#100, r0l
	jsr	@_us60m_power_cap:24
	cmp.b	#100, r0l
	bne	.Lfail5

	; VFO-B simplex badge
	bsr	reset_us_vfo:16
	mov.b	#0x80, r0l
	mov.b	r0l, @proc_eq_and_split_flags:24
	mov.b	#1, r0l
	mov.b	r0l, @vfo_b_mode:24
	mov.l	#5403500, er0			; Ch 5 USB
	mov.l	er0, @vfo_b_freq_hz:24
	sub.b	r0l, r0l
	jsr	@_us60m_badge:24
	cmp.l	#0xc036304d, er0
	bne	.Lfail5
	cmp.l	#0xc0434835, er1		; CH5
	bne	.Lfail5

	; PASS
	sub.l	er0, er0
	rts

.Lfail5:
	mov.l	#5, er0
	bra	fail:16
