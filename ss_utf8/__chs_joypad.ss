// ===============================================================
// 汉化版添加：手柄菜单直接导航公共库实现
// ===============================================================

#z00

#inc_start
	#property	$jp_key_state : intlist[26]
	#property	$jp_key_repeat : intlist[26]
	#property	$jp_push_day : intlist[26]
	#property	$jp_push_ms : intlist[26]
	#property	$jp_cal : intlist[8]

	#property	$jp_focus : int
	#property	$jp_was_joypad : int
	#property	$jp_guard_decide : int
	#property	$jp_wrap : int
	#property	$jp_has_last : int
	#property	$jp_last_x : int
	#property	$jp_last_y : int

	#property	$jp_cnt : int
	#property	$jp_id : intlist[200]
	#property	$jp_x : intlist[200]
	#property	$jp_y : intlist[200]
	#property	$jp_ov_u : intlist[200]
	#property	$jp_ov_d : intlist[200]
	#property	$jp_ov_l : intlist[200]
	#property	$jp_ov_r : intlist[200]
#inc_end

// ---------------------------------------------------------------
// 生命周期与状态控制
// ---------------------------------------------------------------

// 初始化当前菜单/弹窗的手柄导航状态
// $default_id : 默认焦点 ID
// $wrap_mode  : 0 = 不回绕，1 = 边缘回绕
command $$jp_begin(property $default_id : int, property $wrap_mode : int)
{
	$jp_focus = $default_id
	$jp_wrap = $wrap_mode
	$jp_was_joypad = syscom.check_joypad_mode
	$jp_guard_decide = input.decide.is_down
	$jp_has_last = 0
	$jp_last_x = 0
	$jp_last_y = 0
	$jp_cnt = 0
	$$jp_reset_repeat
}

command $$jp_get_focus() : int
{
	return($jp_focus)
}

command $$jp_set_focus(property $btn_id : int)
{
	$jp_focus = $btn_id
}

// 将当前按住的键标记为等待松开状态 (3)，防止进入新界面瞬间误触发
command $$jp_reset_repeat()
{
	property $i : int
	for ($i = 0, $i < 26, $i += 1) {
		$jp_key_repeat[$i] = 0
		if (joypad.key[$i].is_down) {
			$jp_key_state[$i] = 3
		}
		else {
			$jp_key_state[$i] = 0
		}
	}
}

// 决定键防穿透守卫：若进入界面时决定键仍按着，在松开前返回 1
command $$jp_guard_active() : int
{
	if ($jp_guard_decide == 1) {
		if (input.decide.is_down == 0) {
			$jp_guard_decide = 0
		}
		else {
			return(1)
		}
	}
	return(0)
}

// 启用指定舞台的手柄模式，并返回原设置（-1=default, 0=off, 1=on）
// $is_excall : 0 = script，1 = excall.script
command $$jp_enable_stage(property $is_excall : int) : int
{
	property $prev : int
	if ($is_excall == 1) {
		$prev = excall.script.get_allow_joypad_mode_onoff
		excall.script.set_allow_joypad_mode_onoff(1)
	}
	else {
		$prev = script.get_allow_joypad_mode_onoff
		script.set_allow_joypad_mode_onoff(1)
	}
	return($prev)
}

// 恢复指定舞台的手柄模式设置
command $$jp_restore_stage(property $is_excall : int, property $prev : int)
{
	if ($is_excall == 1) {
		if ($prev == -1) {
			excall.script.set_allow_joypad_mode_onoff_default
		}
		else {
			excall.script.set_allow_joypad_mode_onoff($prev)
		}
	}
	else {
		if ($prev == -1) {
			script.set_allow_joypad_mode_onoff_default
		}
		else {
			script.set_allow_joypad_mode_onoff($prev)
		}
	}
}

command $$jp_is_active() : int
{
	return(syscom.check_joypad_mode)
}

// ---------------------------------------------------------------
// 按键连发检测（纯 is_down + 日历毫秒计时，不依赖 input.next）
// ---------------------------------------------------------------

command $$jp_update_repeat()
{
	property $i : int
	property $day_key : int
	property $now_ms : int
	property $next_day : int
	property $next_ms : int
	property $fire : int

	system.get_calendar($jp_cal[0], $jp_cal[1], $jp_cal[2], $jp_cal[3], $jp_cal[4], $jp_cal[5], $jp_cal[6], $jp_cal[7])
	$day_key = $jp_cal[0] * 10000 + $jp_cal[1] * 100 + $jp_cal[2]
	$now_ms = (($jp_cal[4] * 3600 + $jp_cal[5] * 60 + $jp_cal[6]) * 1000) + $jp_cal[7]

	for ($i = 0, $i < 26, $i += 1) {
		$jp_key_repeat[$i] = 0
		if (joypad.key[$i].is_down) {
			if ($jp_key_state[$i] == 0) {
				// 首次按下：立即触发，450ms 后开始连发
				$jp_key_state[$i] = 1
				$jp_key_repeat[$i] = 1
				$next_day = $day_key
				$next_ms = $now_ms + 450
				if ($next_ms >= 86400000) {
					$next_ms -= 86400000
					$next_day += 1
				}
				$jp_push_day[$i] = $next_day
				$jp_push_ms[$i] = $next_ms
			}
			elseif ($jp_key_state[$i] == 1 || $jp_key_state[$i] == 2) {
				$fire = 0
				if ($day_key > $jp_push_day[$i]) {
					$fire = 1
				}
				elseif ($day_key == $jp_push_day[$i] && $now_ms >= $jp_push_ms[$i]) {
					$fire = 1
				}
				if ($fire == 1) {
					$jp_key_state[$i] = 2
					$jp_key_repeat[$i] = 1
					$next_day = $day_key
					$next_ms = $now_ms + 100
					if ($next_ms >= 86400000) {
						$next_ms -= 86400000
						$next_day += 1
					}
					$jp_push_day[$i] = $next_day
					$jp_push_ms[$i] = $next_ms
				}
			}
			// state == 3 : 等待松开，不触发
		}
		else {
			$jp_key_state[$i] = 0
		}
	}
}

command $$jp_key_down(property $k : int) : int
{
	if ($k < 0 || $k >= 26) {
		return(0)
	}
	return($jp_key_repeat[$k])
}

command $$jp_key_held(property $k : int) : int
{
	if ($k < 0 || $k >= 26) {
		return(0)
	}
	return(joypad.key[$k].is_down)
}

command $$jp_up() : int
{
	if ($jp_key_repeat[0] || $jp_key_repeat[16]) {
		return(1)
	}
	return(0)
}

command $$jp_down() : int
{
	if ($jp_key_repeat[1] || $jp_key_repeat[17]) {
		return(1)
	}
	return(0)
}

command $$jp_left() : int
{
	if ($jp_key_repeat[2] || $jp_key_repeat[18]) {
		return(1)
	}
	return(0)
}

command $$jp_right() : int
{
	if ($jp_key_repeat[3] || $jp_key_repeat[19]) {
		return(1)
	}
	return(0)
}

command $$jp_lb() : int
{
	if (joypad.key[9].is_down) {
		return(0)
	}
	return($jp_key_repeat[8])
}

command $$jp_rb() : int
{
	if (joypad.key[8].is_down) {
		return(0)
	}
	return($jp_key_repeat[9])
}

// ---------------------------------------------------------------
// 动态 2D 空间导航注册表
// ---------------------------------------------------------------

command $$jp_clear()
{
	$jp_cnt = 0
}

command $$jp_add(property $id : int, property $x : int, property $y : int)
{
	$$jp_add_ex($id, $x, $y, -1, -1, -1, -1)
}

command $$jp_add_ex(
	property $id : int,
	property $x : int,
	property $y : int,
	property $ov_u : int,
	property $ov_d : int,
	property $ov_l : int,
	property $ov_r : int
)
{
	if ($jp_cnt >= 200) {
		return
	}
	$jp_id[$jp_cnt] = $id
	$jp_x[$jp_cnt] = $x
	$jp_y[$jp_cnt] = $y
	$jp_ov_u[$jp_cnt] = $ov_u
	$jp_ov_d[$jp_cnt] = $ov_d
	$jp_ov_l[$jp_cnt] = $ov_l
	$jp_ov_r[$jp_cnt] = $ov_r
	$jp_cnt += 1
}

// 内部：查找 ID 对应的表下标，不存在返回 -1
command $jp_find_idx(property $id : int) : int
{
	property $i : int
	for ($i = 0, $i < $jp_cnt, $i += 1) {
		if ($jp_id[$i] == $id) {
			return($i)
		}
	}
	return(-1)
}

// 内部：执行单步导航核心逻辑
// $allow_lr : 1 = 允许左右移动焦点，0 = 忽略左右键（供滑块调节）
command $jp_step_impl(property $allow_lr : int) : int
{
	property $i : int
	property $cur : int
	property $cx : int
	property $cy : int
	property $dir : int
	property $ov : int
	property $target_idx : int
	property $best_idx : int
	property $best_score : int
	property $best_ext : int
	property $best_perp : int
	property $dx : int
	property $dy : int
	property $prim : int
	property $perp : int
	property $score : int
	property $ext : int
	property $pass : int
	property $is_vert : int
	property $max_pass : int

	$$jp_update_repeat

	if (syscom.check_joypad_mode == 0) {
		$jp_was_joypad = 0
		return(-1)
	}

	if ($jp_cnt <= 0) {
		return(774)
	}

	// 校验当前焦点是否在可导航表内
	$cur = $jp_find_idx($jp_focus)
	if ($cur == -1) {
		if ($jp_has_last == 1) {
			$best_idx = 0
			$best_score = 99999999
			for ($i = 0, $i < $jp_cnt, $i += 1) {
				$dx = math.abs($jp_x[$i] - $jp_last_x)
				$dy = math.abs($jp_y[$i] - $jp_last_y)
				$score = $dx + $dy
				if ($score < $best_score) {
					$best_score = $score
					$best_idx = $i
				}
			}
			$cur = $best_idx
		}
		else {
			$cur = 0
		}
		$jp_focus = $jp_id[$cur]
	}

	$cx = $jp_x[$cur]
	$cy = $jp_y[$cur]

	// 首次从键鼠切入手柄模式时，直接停留在当前/默认焦点不跳转
	if ($jp_was_joypad == 0) {
		$jp_was_joypad = 1
		$jp_has_last = 1
		$jp_last_x = $cx
		$jp_last_y = $cy
		return($jp_focus)
	}

	// 读取方向输入：0=无, 1=上, 2=下, 3=左, 4=右
	$dir = 0
	if ($$jp_up == 1) {
		$dir = 1
	}
	elseif ($$jp_down == 1) {
		$dir = 2
	}
	elseif ($allow_lr == 1 && $$jp_left == 1) {
		$dir = 3
	}
	elseif ($allow_lr == 1 && $$jp_right == 1) {
		$dir = 4
	}

	if ($dir != 0) {
		$target_idx = -1

		// 1) 优先检查显式方向覆盖（-2 表示明确阻挡边界，停在原地）
		$ov = -1
		if ($dir == 1)     { $ov = $jp_ov_u[$cur] }
		elseif ($dir == 2) { $ov = $jp_ov_d[$cur] }
		elseif ($dir == 3) { $ov = $jp_ov_l[$cur] }
		elseif ($dir == 4) { $ov = $jp_ov_r[$cur] }

		if ($ov == -2) {
			$target_idx = $cur
		}
		elseif ($ov >= 0) {
			$target_idx = $jp_find_idx($ov)
		}

		// 2) 分方向圆锥约束的 2D 空间搜索
		//    第 0 遍：对齐通道（避免跨屏远距离跳转）
		//    第 1 遍：方向圆锥（垂直优先邻行，水平 45 度圆锥）
		//    第 2 遍：半平面兜底（仅稀疏回绕布局 $jp_wrap == 1 启用）
		if ($target_idx == -1) {
			$is_vert = ($dir == 1 || $dir == 2)
			if ($jp_wrap == 1) {
				$max_pass = 3
			}
			else {
				$max_pass = 2
			}
			for ($pass = 0, $pass < $max_pass, $pass += 1) {
				$best_idx = -1
				$best_score = 99999999
				for ($i = 0, $i < $jp_cnt, $i += 1) {
					if ($i == $cur) {
						continue
					}
					$dx = $jp_x[$i] - $cx
					$dy = $jp_y[$i] - $cy
					$prim = 0
					$perp = 0
					if ($dir == 1) {
						if ($dy >= -8) { continue }
						$prim = -$dy
						$perp = math.abs($dx)
					}
					elseif ($dir == 2) {
						if ($dy <= 8) { continue }
						$prim = $dy
						$perp = math.abs($dx)
					}
					elseif ($dir == 3) {
						if ($dx >= -8) { continue }
						$prim = -$dx
						$perp = math.abs($dy)
					}
					elseif ($dir == 4) {
						if ($dx <= 8) { continue }
						$prim = $dx
						$perp = math.abs($dy)
					}

					if ($pass == 0) {
						if ($is_vert == 1) {
							if ($perp > 28 || $prim > 180) { continue }
							$score = $prim + $perp * 2
						}
						else {
							if ($perp > 24 || $prim > 520) { continue }
							$score = $prim + $perp * 3
						}
					}
					elseif ($pass == 1) {
						if ($is_vert == 1) {
							if ($perp > $prim * 2) { continue }
							$score = $prim * 3 + $perp * 2
						}
						else {
							if ($perp > $prim) { continue }
							$score = $prim + $perp * 3
						}
					}
					else {
						$score = $prim + $perp * 3
					}

					if ($score < $best_score) {
						$best_score = $score
						$best_idx = $i
					}
				}
				if ($best_idx != -1) {
					$target_idx = $best_idx
					break
				}
			}
		}

		// 3) 边缘回绕
		if ($target_idx == -1 && $jp_wrap == 1) {
			$best_idx = -1
			$best_ext = -99999999
			$best_perp = 99999999
			for ($i = 0, $i < $jp_cnt, $i += 1) {
				if ($i == $cur) {
					continue
				}
				$dx = $jp_x[$i] - $cx
				$dy = $jp_y[$i] - $cy
				if ($dir == 1) {
					$ext = $jp_y[$i]
					$perp = math.abs($dx)
				}
				elseif ($dir == 2) {
					$ext = -$jp_y[$i]
					$perp = math.abs($dx)
				}
				elseif ($dir == 3) {
					$ext = $jp_x[$i]
					$perp = math.abs($dy)
				}
				else {
					$ext = -$jp_x[$i]
					$perp = math.abs($dy)
				}
				if ($best_idx == -1) {
					$best_idx = $i
					$best_ext = $ext
					$best_perp = $perp
				}
				elseif ($ext > $best_ext + 24) {
					$best_idx = $i
					$best_ext = $ext
					$best_perp = $perp
				}
				elseif ($ext >= $best_ext - 24 && $perp < $best_perp) {
					$best_idx = $i
					$best_ext = $ext
					$best_perp = $perp
				}
			}
			if ($best_idx != -1) {
				$target_idx = $best_idx
			}
		}

		if ($target_idx != -1) {
			$cur = $target_idx
			$jp_focus = $jp_id[$cur]
		}
	}

	$jp_has_last = 1
	$jp_last_x = $jp_x[$cur]
	$jp_last_y = $jp_y[$cur]
	return($jp_focus)
}

command $$jp_step() : int
{
	return($jp_step_impl(1))
}

command $$jp_step_no_lr() : int
{
	return($jp_step_impl(0))
}
