; Shared 28-byte operating-screen menu/power toast formatter for Shift MULTI.
	.h8300sx
	.include "include/dynamic_power.inc"
	.global sm_format_menu_toast
	DP_DEFINE_FORMAT_MENU_TOAST sm_format_menu_toast
