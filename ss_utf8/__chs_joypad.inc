// ---------------------------------------------------------------
// 汉化版添加：手柄菜单直接导航公共库
// ---------------------------------------------------------------
// 参考《Summer Pockets Sunnyside Stories 体験版》的 __lib_joypad.ss：
//   - 进入菜单时启用当前舞台的手柄模式（set_allow_joypad_mode_onoff(1)），
//     引擎在检测到手柄输入时自动隐藏鼠标光标并禁用左摇杆模拟鼠标；
//   - 使用方向键 (0..3) 或左摇杆 (16..19) 在当前可操作按钮间按 2D 空间位置
//     直接切换焦点，支持按住连发（450ms 延迟 / 100ms 间隔）；
//   - 按键边沿检测基于 joypad.key[].is_down() + system.get_calendar()，
//     不依赖调用循环是否执行 input.next。
//
// joypad.key 常用编号：
//   0/1/2/3   : 十字键 上/下/左/右
//   4         : A / 决定（随引擎手柄设置 A/B 互换）
//   5         : B / 取消（随引擎手柄设置 A/B 互换）
//   6/7       : X / Y
//   8/9       : LB / RB
//   10/11     : LT / RT
//   16/17/18/19 : 左摇杆 上/下/左/右
//   20/21/22/23 : 右摇杆 上/下/左/右

// 生命周期 / 状态控制
#command $$jp_begin(int, int)
#command $$jp_get_focus : int
#command $$jp_set_focus(int)
#command $$jp_reset_repeat
#command $$jp_guard_active : int
#command $$jp_enable_stage(int) : int
#command $$jp_restore_stage(int, int)
#command $$jp_is_active : int

// 按键连发与查询
#command $$jp_update_repeat
#command $$jp_key_down(int) : int
#command $$jp_key_held(int) : int
#command $$jp_up : int
#command $$jp_down : int
#command $$jp_left : int
#command $$jp_right : int
#command $$jp_lb : int
#command $$jp_rb : int

// 动态 2D 空间导航注册表
#command $$jp_clear
#command $$jp_add(int, int, int)
#command $$jp_add_ex(int, int, int, int, int, int, int)
#command $$jp_step : int
#command $$jp_step_no_lr : int
