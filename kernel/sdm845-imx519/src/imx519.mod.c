#include <linux/module.h>
#include <linux/export-internal.h>
#include <linux/compiler.h>

MODULE_INFO(name, KBUILD_MODNAME);

__visible struct module __this_module
__section(".gnu.linkonce.this_module") = {
	.name = KBUILD_MODNAME,
	.init = init_module,
#ifdef CONFIG_MODULE_UNLOAD
	.exit = cleanup_module,
#endif
	.arch = MODULE_ARCH_INIT,
};



static const struct modversion_info ____versions[]
__used __section("__versions") = {
	{ 0xf23ff27, "i2c_register_driver" },
	{ 0x7a4b0396, "regulator_bulk_enable" },
	{ 0x7c9a7371, "clk_prepare" },
	{ 0x7ec0373e, "_dev_err" },
	{ 0xba908dc8, "regulator_bulk_disable" },
	{ 0x815588a6, "clk_enable" },
	{ 0x86ad8201, "gpiod_set_value_cansleep" },
	{ 0xc3055d20, "usleep_range_state" },
	{ 0xb077e70a, "clk_unprepare" },
	{ 0xb6e6d99d, "clk_disable" },
	{ 0x9bf4bfe3, "cci_multi_reg_write" },
	{ 0x9be3ff6f, "__v4l2_ctrl_handler_setup" },
	{ 0xbed9e63e, "cci_write" },
	{ 0xe3ca48c3, "v4l2_async_unregister_subdev" },
	{ 0xb27206ba, "v4l2_ctrl_handler_free" },
	{ 0x4fa8e2eb, "__pm_runtime_disable" },
	{ 0x52f3d4a2, "__pm_runtime_set_status" },
	{ 0x505f038c, "__v4l2_subdev_state_get_format" },
	{ 0x4dfa8d4b, "mutex_lock" },
	{ 0x3bc1a55d, "__v4l2_subdev_state_get_crop" },
	{ 0x3213f038, "mutex_unlock" },
	{ 0xe5812d2e, "pm_runtime_get_if_in_use" },
	{ 0xa65cad87, "__pm_runtime_idle" },
	{ 0x7a9e8129, "__v4l2_ctrl_modify_range" },
	{ 0x18fbe5a9, "__dynamic_dev_dbg" },
	{ 0xf0fdf6cb, "__stack_chk_fail" },
	{ 0xb424812a, "i2c_del_driver" },
	{ 0x9309b75a, "__v4l2_ctrl_s_ctrl" },
	{ 0xe2822320, "__v4l2_find_nearest_size" },
	{ 0xf9a5273c, "devm_kmalloc" },
	{ 0xf7b1f739, "v4l2_i2c_subdev_init" },
	{ 0xfdb032fc, "of_match_device" },
	{ 0xdcb764ad, "memset" },
	{ 0xe170e70c, "__dev_fwnode" },
	{ 0xa9fcf372, "fwnode_graph_get_next_endpoint" },
	{ 0x70bf88b5, "v4l2_fwnode_endpoint_alloc_parse" },
	{ 0xea14b5e5, "v4l2_fwnode_endpoint_free" },
	{ 0xa41c47e5, "devm_cci_regmap_init_i2c" },
	{ 0x41b8a69c, "devm_clk_get" },
	{ 0x556e4390, "clk_get_rate" },
	{ 0x108bc5a7, "dev_err_probe" },
	{ 0xe9b595f0, "_dev_info" },
	{ 0xe4709944, "devm_regulator_bulk_get" },
	{ 0x40622a90, "devm_gpiod_get_optional" },
	{ 0x40ef4f7d, "cci_read" },
	{ 0xdeef1ec8, "pm_runtime_enable" },
	{ 0x2ed4ee1, "v4l2_ctrl_handler_init_class" },
	{ 0xcefb0c9f, "__mutex_init" },
	{ 0xa8a0c4c8, "v4l2_ctrl_new_std" },
	{ 0xacb1f532, "v4l2_ctrl_new_int_menu" },
	{ 0xb049d13f, "v4l2_ctrl_new_std_menu_items" },
	{ 0x304a9e4b, "v4l2_fwnode_device_parse" },
	{ 0x15447f34, "v4l2_ctrl_new_fwnode_properties" },
	{ 0x5780897b, "media_entity_pads_init" },
	{ 0x456306c2, "__v4l2_async_register_subdev_sensor" },
	{ 0xf950c61d, "__v4l2_ctrl_grab" },
	{ 0x614a276e, "__pm_runtime_resume" },
	{ 0xa65c6def, "alt_cb_patch_nops" },
	{ 0x5a0e517f, "_dev_warn" },
	{ 0xd86d5bf3, "v4l2_ctrl_subdev_subscribe_event" },
	{ 0xede6f914, "v4l2_event_subdev_unsubscribe" },
	{ 0x3cb2c6ae, "module_layout" },
};

MODULE_INFO(depends, "v4l2-cci,videodev,v4l2-async,v4l2-fwnode,mc");

MODULE_ALIAS("of:N*T*Csony,imx519");
MODULE_ALIAS("of:N*T*Csony,imx519C*");
