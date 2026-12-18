; Shared 28-byte operating-screen menu/power toast formatter for Menu Favorites.
	.h8300sx
	.include "include/dynamic_power.inc"
	.global _fav_format_menu_toast
	DP_DEFINE_FORMAT_MENU_TOAST _fav_format_menu_toast
