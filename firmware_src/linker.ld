/* Linker script for QK80 MK2 AT32F435 custom "Live" theme extension.
 *
 * Strictly confined to unused internal flash (0x080B6800..0x080FE7FF, 288 KB)
 * and a tiny 4 KB static .bss slice (0x2007A000..0x2007AFFF), well above the
 * measured peak stock malloc address (0x20064B74 on Meow/Eva) and 20 KB below
 * the initial MSP (0x20080000).
 *
 * The 110 KB live canvas + 112 KB staging buffer are dynamically allocated via
 * stock malloc/free ONLY when Themes -> Live is active.
 */

MEMORY
{
    FLASH (rx) : ORIGIN = 0x080B6800, LENGTH = 0x048000
    RAM   (rw) : ORIGIN = 0x2007A000, LENGTH = 0x001000
}

SECTIONS
{
    .text : ALIGN(4)
    {
        KEEP(*(.text.fault_to_bootloader))
        KEEP(*(.text.hook_uart_5x_trampoline))
        KEEP(*(.text.hook_set_theme_palette_trampoline))
        *(.text*)
        *(.rodata*)
        KEEP(*(.rodata.fw_version))
        . = ALIGN(4);
    } > FLASH

    .data : ALIGN(4)
    {
        *(.data*)
        . = ALIGN(4);
    } > RAM AT > FLASH

    .bss (NOLOAD) : ALIGN(4)
    {
        __custom_bss_start = .;
        *(.bss*)
        *(COMMON)
        . = ALIGN(4);
        __custom_bss_end = .;
    } > RAM

    /DISCARD/ :
    {
        *(.ARM.exidx*)
        *(.ARM.extab*)
        *(.comment*)
        *(.note*)
    }
}

ASSERT(SIZEOF(.data) == 0, "Initialized .data is forbidden: use const .rodata or init in hook_early_boot_wdt");
