; FT-891 US 60 m VFO Operation (MAIN 01-10)
; Zero private RAM, zero FRAM. Fail-closed on unmodified stock US hardware only.
;
; Entry points:
;   _us60m_check_tx  — wraps jsr vfo_check_tx_freq_allowed at 0x026BA0 & 0x027594.
;                      Preserves caller registers; returns Carry C=1 allowed, C=0 inhibited.
;   _us60m_power_cap — wraps jsr tx_power_clamp_passthrough at 0x02BBEC inside
;                      tx_power_get_effective. Clamps r0l <= 9 W inside 5351.5-5366.5 kHz
;                      (VFO + M-503/M-508), covering RF DAC/ALC, CAT PC;, and CAT AI1;.
;   _us60m_badge     — Badge Bus slot 3 (0x4D00C). Shows 60M / CH1..CH5 on eligible VFO
;                      discrete channels, and 60M / 9W in the 9.15 W ERP sub-band & M-503/M-508.

	.h8300sx
	.text
	.align 2
	.global _us60m_check_tx, _us60m_power_cap, _us60m_badge

; ---------------------------------------------------------------------------
; Internal: test positively identified unmodified stock US hardware.
;   (jumper_config_lo & 0x67) == 0x00 && (region_band_config_flags & 0xE0) == 0xA0
; Returns Z=1 (BEQ) on match, Z=0 (BNE) otherwise. Clobbers r0l and CCR only.
; ---------------------------------------------------------------------------
_us60m_is_stock_us:
	mov.b	@jumper_config_lo:24, r0l
	and.b	#0x67, r0l
	bne	.Lus_done
	mov.b	@region_band_config_flags:24, r0l
	and.b	#0xe0, r0l
	cmp.b	#0xa0, r0l
.Lus_done:
	rts

; ---------------------------------------------------------------------------
; Internal: classify plain-VFO simplex US 60 m eligibility.
;   Input:  r0l = raw operating_mode byte, er1 = frequency in Hz (u32)
;   Output: r0l = 0 (denied), 1/2/4/5 (discrete Ch 1/2/4/5), 9 (9.15 W sub-band)
;   Clobbers r0 and CCR only; preserves er1-er7.
; ---------------------------------------------------------------------------
_us60m_classify_vfo:
	mov.b	r0l, r0h			; save raw operating_mode
	bsr	_us60m_is_stock_us:16
	bne	.Lcl_deny
	btst	#7, @radio_mode_flags:24	; reject Service Alignment Mode
	bne	.Lcl_deny
	btst	#3, @panel_test_mode_flags:24	; reject LCD/LED test mode
	bne	.Lcl_deny
	mov.b	@vfo_memory_mode_flags:24, r0l
	and.b	#0x7e, r0l			; require plain VFO (not Mem/MT/HOME/PMS/QMB)
	bne	.Lcl_deny
	btst	#4, @proc_eq_and_split_flags:24	; require SPLIT clear
	bne	.Lcl_deny
	btst	#5, @vfo_temp_and_tx_flags:24	; reject CW AUTO MODE temporary switch
	bne	.Lcl_deny
	btst	#7, @vfo_a_clarifier_flags:24	; Clarifier OFF -> always OK
	beq	.Lcl_clar_ok
	mov.l	er0, @-er7
	mov.l	@clar_xit_marker:24, er0
	cmp.l	#0x43585431, er0		; 'CXT1' (clar-xit installed)?
	bne	.Lcl_use_menu
	mov.l	@er7+, er0
	jsr	@clar_xit_effective_mode:24	; r0l = effective 05-18 (preserves r0h, er1..er6)
	bra	.Lcl_check_mode
.Lcl_use_menu:
	mov.l	@er7+, er0
	mov.b	@menu_clar_select:24, r0l
.Lcl_check_mode:
	and.b	#0x03, r0l			; 0=RX(RIT ok), 1=TX(XIT), 2=TRX
	bne	.Lcl_deny
.Lcl_clar_ok:
	btst	#7, r0h				; reject fixed 5 MHz channel preset flag
	bne	.Lcl_deny
	and.b	#0x0f, r0h
	cmp.b	#2, r0h				; CW-U
	beq	.Lcl_cw
	cmp.b	#3, r0h				; CW-L
	beq	.Lcl_cw
	cmp.b	#1, r0h				; USB
	beq	.Lcl_usb
	cmp.b	#9, r0h				; DATA-U
	beq	.Lcl_usb
.Lcl_deny:
	sub.b	r0l, r0l
	rts

.Lcl_cw:
	cmp.l	#5351800, er1			; 5351.5 kHz + 300 Hz CW guard
	blo	.Lcl_cw_ch
	cmp.l	#5366200, er1			; 5366.5 kHz - 300 Hz CW guard
	bls	.Lcl_sub
.Lcl_cw_ch:
	cmp.l	#5332000, er1
	beq	.Lcl_ch1
	cmp.l	#5348000, er1
	beq	.Lcl_ch2
	cmp.l	#5373000, er1
	beq	.Lcl_ch4
	cmp.l	#5405000, er1
	beq	.Lcl_ch5
	sub.b	r0l, r0l
	rts

.Lcl_usb:
	cmp.l	#5351500, er1			; suppressed carrier lower edge
	blo	.Lcl_usb_ch
	cmp.l	#5363500, er1			; keeps +3.0 kHz upper sideband <= 5366.5 kHz
	bls	.Lcl_sub
.Lcl_usb_ch:
	cmp.l	#5330500, er1			; 5332.0 kHz center (-1.5 kHz carrier)
	beq	.Lcl_ch1
	cmp.l	#5346500, er1			; 5348.0 kHz center (-1.5 kHz carrier)
	beq	.Lcl_ch2
	cmp.l	#5371500, er1			; 5373.0 kHz center (-1.5 kHz carrier)
	beq	.Lcl_ch4
	cmp.l	#5403500, er1			; 5405.0 kHz center (-1.5 kHz carrier)
	beq	.Lcl_ch5
	sub.b	r0l, r0l
	rts

.Lcl_ch1:
	mov.b	#1, r0l
	rts
.Lcl_ch2:
	mov.b	#2, r0l
	rts
.Lcl_ch4:
	mov.b	#4, r0l
	rts
.Lcl_ch5:
	mov.b	#5, r0l
	rts
.Lcl_sub:
	mov.b	#9, r0l
	rts

; ---------------------------------------------------------------------------
; MAIN hooks (0x026BA0 and 0x027594, jsr): _us60m_check_tx
;   Calls stock vfo_check_tx_freq_allowed first; only checks US 60 m VFO when
;   stock returned C=0 (inhibited). Preserves all registers; updates Carry C.
; ---------------------------------------------------------------------------
_us60m_check_tx:
	jsr	@vfo_check_tx_freq_allowed:24
	bcs	.Ltx_stock_ok
	stm.l	er0-er1, @-er7
	mov.l	@active_vfo_freq_hz:24, er1
	btst	#5, @band_step_flags:24
	beq	.Ltx_have_hz
	mov.l	@vfo_direct_freq_hz_buf:24, er1
.Ltx_have_hz:
	mov.b	@operating_mode:24, r0l
	bsr	_us60m_classify_vfo:16
	mov.b	r0l, r0l
	bne	.Ltx_allow
	ldm.l	@er7+, er0-er1
	andc	#0xfe, ccr			; C=0 (inhibited)
	rts
.Ltx_allow:
	ldm.l	@er7+, er0-er1
	orc	#0x01, ccr			; C=1 (allowed)
.Ltx_stock_ok:
	rts

; ---------------------------------------------------------------------------
; MAIN hook (0x02BBEC, jsr): _us60m_power_cap
;   Wraps tx_power_clamp_passthrough inside tx_power_get_effective.
;   Clamps effective TX power to <= 9 W inside 5351.5-5366.5 kHz on unmodified
;   US units (covers RF DAC/ALC, CAT PC;, and CAT AI1; without touching FRAM).
; ---------------------------------------------------------------------------
_us60m_power_cap:
	jsr	@tx_power_clamp_passthrough:24
	cmp.b	#9, r0l
	bls	.Lpwr_done
	stm.l	er0-er1, @-er7
	bsr	_us60m_is_stock_us:16
	bne	.Lpwr_pass
	btst	#7, @radio_mode_flags:24	; never clamp in Service Alignment Mode
	bne	.Lpwr_pass
	mov.l	@synth_tx_effective_hz:24, er1
	cmp.l	#5351500, er1
	blo	.Lpwr_pass
	cmp.l	#5366500, er1
	bhi	.Lpwr_pass
	ldm.l	@er7+, er0-er1
	mov.b	#9, r0l
	rts
.Lpwr_pass:
	ldm.l	@er7+, er0-er1
.Lpwr_done:
	rts

; ---------------------------------------------------------------------------
; Badge Bus slot 3 (0x4D00C): _us60m_badge
;   Input: r0l = 0 (RX) or 0x10 (TX). Preserves ER4-ER7.
;   Returns ER0 = top row (or 0 to withdraw), ER1 = bottom row, ER2 = compact.
; ---------------------------------------------------------------------------
_us60m_badge:
	mov.b	@vfo_memory_mode_flags:24, r0l
	and.b	#0x7e, r0l
	bne	.Lbg_check_mem
	btst	#7, @proc_eq_and_split_flags:24
	bne	.Lbg_vfo_b
	mov.b	@vfo_a_mode:24, r0l
	mov.l	@vfo_a_freq_hz:24, er1
	bra	.Lbg_eval
.Lbg_vfo_b:
	mov.b	@vfo_b_mode:24, r0l
	mov.l	@vfo_b_freq_hz:24, er1
.Lbg_eval:
	bsr	_us60m_classify_vfo:16
	mov.b	r0l, r0l
	beq	.Lbg_off
	cmp.b	#9, r0l
	beq	.Lbg_9w
	mov.l	#0xc0434830, er1		; 0xC0 'C' 'H' '0'
	add.b	r0l, r1l			; -> CH1 / CH2 / CH4 / CH5
	mov.l	#0xc036304d, er0		; 0xC0 '6' '0' 'M'
	mov.l	er1, er2
	rts

.Lbg_check_mem:
	cmp.b	#0x40, r0l			; plain Memory mode only
	bne	.Lbg_off
	bsr	_us60m_is_stock_us:16
	bne	.Lbg_off
	btst	#7, @radio_mode_flags:24
	bne	.Lbg_off
	btst	#3, @panel_test_mode_flags:24
	bne	.Lbg_off
	btst	#4, @proc_eq_and_split_flags:24	; SPLIT clear
	bne	.Lbg_off
	mov.b	@active_mem_ch:24, r0l
	cmp.b	#0x75, r0l			; fixed 5 MHz preset (M-501..M-510)
	blo	.Lbg_off
	mov.l	@synth_tx_effective_hz:24, er1
	cmp.l	#5351500, er1
	blo	.Lbg_off
	cmp.l	#5366500, er1
	bhi	.Lbg_off
.Lbg_9w:
	mov.l	#0xc036304d, er0		; 0xC0 '6' '0' 'M'
	mov.l	#0xe0395720, er1		; 0xE0 '9' 'W' ' '
	mov.l	er1, er2
	rts
.Lbg_off:
	sub.l	er0, er0
	rts
