; Optional Clarifier effective-mode ABI (CXT1 at 0x405f8, entry at 0x405fc).
; Returns r0l = effective Clarifier select (0=RX, 1=TX, 2=TRX), Z set iff 0.
; Preserves r0h and er1..er6.
	.h8300sx
	.section .text
	.align 2
	.global _cx_api_effective_mode
_cx_api_effective_mode:
	jmp	@_cx_effective_mode:24
