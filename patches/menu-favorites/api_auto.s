; Optional auto-power live recall ABI (FDP1 at 0x43fec). Immediately precedes FBM1 at 0x43ff4.
	.h8300sx
	.section .text
	.align 2
	.global fav_recall_auto_pwr_entry
fav_recall_auto_pwr_entry:
	jmp	@_fav_recall_auto_pwr:24
