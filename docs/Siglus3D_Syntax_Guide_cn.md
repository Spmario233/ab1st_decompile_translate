# Siglus 3D 渲染语法分析指南

> 以《Rewrite Harvest festa!／リライトクエスト》（SiglusEngine）的 3D 迷宫探索为样本
> 分析对象：E:\Games\RewriteHf\output_20261116_153438_602260200 下的 *.ss / *.inc（Scene.pck 编译前源码，Shift-JIS）
> 参考：SiglusManual.txt（日文新版手册）、SiglusManual_cn.txt（旧版中文手册）、siglus-ssu manual_cn.md

**目录**：[0 摘要](#0-摘要先给结论) ｜ [1 引擎设施](#1-引擎提供的-3d-设施) ｜ [2 代码地图](#2-代码地图分析入口) ｜ [3 对象树](#3-对象树一次构建逐帧改参数) ｜ [4 几何生成](#4-每帧的几何生成z10) ｜ [5 相机](#5-相机与移动演出) ｜ [6 雾/背景/光照](#6-雾背景全景光照) ｜ [7 地图数据](#7-地图数据表-a--表-b) ｜ [8 语法坑](#8-语法要点与坑siglus-语言侧) ｜ [9 复刻骨架](#9-复刻骨架自己摆一个-3d-房间) ｜ [10 与手册差异](#10-与手册的差异--未文档化-api-清单) ｜ [11 附录](#11-附录其它-3d-相关语法本作未使用但引擎支持) ｜ [12 待验证](#12-待验证--可继续挖的点)

---

## 0. 摘要（先给结论）

1. **本作的 3D 迷宫不是用 .x 网格模型做的**。整个迷宫由数百个「2D 图片对象」构成：把普通 `object` 的 `world` 设为 `0` 之后，该对象及其子对象就变成**世界空间中的带纹理四边形（quad）**，由 `x/y/z`、`center_x/y/z`、`scale_*`、`rotate_*` 定位，交给 Direct3D 做透视投影。
2. 所以所谓「3D 渲染逻辑」= **每帧根据地图位表重新摆放 500 多个 quad**（墙／门／角／地面／天花板），再摆一台相机。引擎只提供「世界／相机／quad 光栅化／雾／深度缓冲」，其余全部在脚本里算。
3. 脚本层是一个叫 **ＤＧ（Dungeon Game）** 的子框架（`_sys60_dg0*.inc` + `sys60_dg00_*`），与剧情脚本通过 `@@map_start / @@dg_set / @@tbl_load / @@obj_create / @@dg_do` 这组宏对接。
4. 手册里「ワールドに関しては未実装です（世界尚未实现）」「３Ｄ模型相关命令尚未充分实现」的说法**只对 `create_mesh` / `create_billboard` 成立**；「把普通对象放进世界当 quad 用」这条路是完整可用的，只是完全没写进文档 —— 本指南主要就是补这一块。

坐标系与单位（本作约定，非引擎强制）：

| 项目 | 值 | 说明 |
|---|---|---|
| 1 格（cell） | 512 单位 | `x/z` 平面 |
| 墙高／天花板 | 256 单位 | 地面 y=0，天花板 y=256 |
| +X | 东（地图 +x，「Ｒ」方向） | |
| +Z | 北（地图 +y，「Ｔ」方向） | 低视点朝北时 `pint.z += 1000` |
| +Y | 上 | `set_camera_up(0,1,0)` |
| 旋转 | 0.1 度／单位 | `900` = 90°，`3600` = 360° |
| 缩放 | 1/1000 | `1000` = 等倍 |
| 不透明度 | 0–255 | `tr` |
| 视野角 | 0.1 度／单位 | `700` = 70.0° |

---

## 1. 引擎提供的 3D 设施

### 1.1 世界（world）

`gameexe.ini`：

```ini
// ■ワールド
//  ３Ｄ空間をワールドと呼びます。
//  ３Ｄを使用しない場合は使うことはありません。
#WORLD.CNT = 4
```

- 世界是**全局数组** `world[0..N-1]`，不是对象属性；脚本里直接写 `world[0].xxx`。
- 本作只用 `world[0]`。全脚本中唯一一处赋值：`sys60_dg00_fd_main00.ss:80` 的 `fobj[_ObjDgFdp].world = 0`。
- `#WORLD.CNT` 必须 ≥ 用到的编号（手册只写「指定世界的个数」，并注明未实现）。

world 型成员（旧手册已列全，本作实际使用者加 ★）：

```text
★ camera_eye_x / _y / _z          int        相机位置（世界坐标）
  camera_eye_*_eve                intevent   ★ *.eve.set(值, ms, 重复, 速度模式) 做补间
★ camera_pint_x / _y / _z         int        注视点（point at）
  camera_pint_*_eve               intevent   ★
★ camera_up_x / _y / _z           int        上方向
★ camera_view_angle               int        视野角（0.1 度）
  mono                            int        单色化
  init / get_no                               初始化／取编号
★ set_camera_eye(x,y,z)                      立即设相机位置
  calc_camera_eye(x,y,z)                     以相对量设置
★ set_camera_pint(x,y,z)
  calc_camera_pint(x,y,z)
★ set_camera_up(x,y,z)
★ set_camera_eve_xz_rotate(x,z,ms,rep,speed) 让 eye 绕 pint 在 XZ 平面公转（高视点转向用）
```

> `set_camera_eye` 不是「让相机看向 eye」；eye 与 pint 是两个独立点，引擎自己算 view 矩阵。若 eye == pint，矩阵退化（画面全黑／闪烁）——这正是本作 180° 转向必须拆成两段 90° 的根本原因（见 §5.4）。

### 1.2 对象即多边形（本作核心）

`object` 型（新版日文手册 SiglusManual.txt 约 16800 行）中与 3D 相关的成员：

```text
属性  int      world            所属世界；不设=2D 绘制，设 0=进入 world[0] 的 3D 管线
属性  int      z                3D 深度（2D 时不用）
属性  int      center_x/_y/_z   旋转・缩放基准点（像素坐标；3D 时 = quad 锚点）
属性  int      rotate_x/_y/_z   旋转（0.1 度）
属性  int      scale_x/_y/_z    缩放（1000 = 1 倍）
属性  int      fog_use          是否受雾影响
属性  int      light_no         光照编号（-1 = 不用光照）
属性  int      culling          背面剔除（1 = 剔除）
属性  int      alpha_test       alpha 测试（1 = 按 alpha 切孔并写深度）
属性  int      alpha_blend      alpha 混合（1 = 半透明，不写深度）
属性  objectlist child          子对象（可无限嵌套）
属性  intlist  f                通用整型数组（「汎用フラグ」，自由使用；需 resize 后索引）
命令  void     create(file, disp, x, y, patno)      读入图片（3D 时 = 一块贴图 quad）
命令  void     change_file(file)                    换图（保留其它参数，本作换墙贴图用）
命令  void     create_mesh(file_x)                  .x 网格（手册标注未实装，本作未用）
命令  void     create_billboard(file)               公告板（手册标注未实装，本作未用）
命令  void     set_pos(x,y[,z]) / set_rotate(x,y[,z]) / set_scale(x,y[,z]) / set_center(x,y[,z])
命令  void     add_hints(no_event=?)                鼠标拾取提示（本作注释掉了）
```

**关键点（手册没写，由本作逆向得出）**：

- `create` 的参数顺序是 `(文件名, 显示flag, x, y, patno)`，**不是** `(文件名, patno, ...)`（日文手册 8874–8877 行可证）。
- 把 `world` 设为 0 后，`x/y/z` 变成**世界坐标**（不再是屏幕像素），`center_x/y` 变成 quad 内的旋转锚点（像素），`rotate_*` 生效。
- **1 像素 = 1 世界单位**：墙图 `dg_fdp_wd010` 的 `center_x=256`（宽的一半）配 `x = 512*cx + 32`，正好覆盖一格宽；`center_y=0`（底边锚点）配 `y=0`，再配天花板 y=256 ⇒ 图高 256。
- 子对象**继承**父的坐标／透明度／显示／order（加法／乘法），**不继承** patno；旧手册说 `world` 不继承，但本作只给父对象 `fobj[101]` 设了 `world=0`，552 个子对象全部正确 3D 渲染 ⇒ 实现上子对象沿用父级 world（该条已过时）。
- 因为没有「顶点」概念，**做不出非矩形面**：斜面、三角形都靠「矩形 + 贴图 alpha 切孔 + alpha_test」（本作墙角就是 32 宽的 alpha 条）。

### 1.3 三种 3D 对象对比

| 种类 | 创建命令 | 几何 | 本作是否使用 |
|---|---|---|---|
| 图片 quad（本文重点） | `create()` + 设 `world` | 1 个矩形，贴图 = 图片 | ★ 全部使用 |
| 网格（.x） | `create_mesh()` | 任意三角网格 | 未用（手册标注未实装） |
| 公告板 | `create_billboard()` | 永远面向相机的矩形 | 未用（本作用 `rotate_y = 玩家朝向` 手工实现，见 §4.3(6)） |

---

## 2. 代码地图（分析入口）

| 文件 | 行数 | 职责 |
|---|---|---|
| `seen09100_f01.ss` | 2325 | 剧情侧。129–137 行是标准启动序列：`@@map_start → @@dg_set → @@kw_set → @@tbl_load → @@tbl_update → @@obj_create → @@evf_view_in` |
| `sys60_dg00_fd_main00.ss` | 2325 | **核心**。`#z00` 建对象树；`#z10` 每帧生成几何 + 摆相机；`#z11` 显隐／淡入淡出 |
| `sys60_dg00_fd_main01.ss` | 2376 | 输入 → 转向／移动判定 → 相机补间 → 背景卷动 |
| `sys60_dg00_fd_main02.ss` | 1423 | 暂停／QU 帧／EV 帧／战斗帧的镜头演出、remote 转移动 |
| `sys60_dg00_fd_mapw00.ss` | — | 右上角小地图（**2D**，只是把同一张表画成方块） |
| `sys60_dg00_map_tool00.ss` | 2670 | 主循环 `#z61`：`while(1){ @DgMapMain_DoScriptCtrl(); @DgFd_DoFd(); }` |
| `_sys60_dg02.inc` | 4064 | 地图表 A/B 的**位布局**与读写宏（`DgMapTbl_SetGd` / `DgMapTbl_SetWd`） |
| `_sys60_dg03.inc` | 586 | 对象编号／order／层／几何常量（`_ObjDgFdp*`、`_DgFdpGdMax` …） |
| `_sys60_dg00.inc` | 387 | DG 全局资源表（对象 100–139 用途一览在注释里） |
| `gameexe.ini` | — | `#WORLD.CNT=4`、`#OBJECT.CNT=140`；对象 115–126、136 标 `SPACE_HIDE=1`（按空格跟消息窗一起隐藏） |

资产（g00 目录，每个文件 = 一个多 pattern 图集）：

```text
dg_fdp_gd010/020/040/050        地面（石/土/森/夜森）
dg_fdp_wd010/011/020/021/...    墙+门+角+天花板 6 pattern（010=低视点用，011=高视点用）
dg_fdp_ply01                    玩家标记（11 frame 循环）
dg_fdp_tool00                   地图道具图标
dg_fdn_radius00                 玩家脚下光环（高视点）
dg_fdb_bg040/050/090/100        背景全景（森/夜森/毒/星空）
dg_fdm_*, dg_fd_mapw_*          菜单条、小地图
```

---

## 3. 对象树：一次构建，逐帧改参数

`sys60_dg00_fd_main00.ss` 的 `#z00`（16–429 行）把整个 3D 场景建成 `front.object[100..107]` 的树：

| 对象号 | 名称 | 子对象数 | 内容 |
|---|---|---|---|
| 100 | フィールド（背景） | 2 | 背景全景两张（各 2048 宽，左右拼接） |
| 101 | フィールド（ポリゴン） | 552 | **3D 主体**：0–59 地面、60–539 墙/门/角/天花板、540/541 玩家标记、542–551 道具图标 |
| 102 | フィールド（テスト） | 521 | 调试用 2D 俯视图（全部 `if (0)` 包住，未启用） |
| 103 | フィールド（メニュー） | 9 | 顶部 MENU 按钮条（2D） |
| 104 | フィールド（ナビ） | 6 | 鼠标导航圆环（2D） |
| 105 | キャラ窓 | 45 | 底部队伍头像／HP/MP（2D） |
| 106 | マップ窓 | 525 | 右上小地图（2D） |
| 107 | フィールド（フィルタ） | 1 | 全屏黑，用于淡入淡出（2D） |

编号宏在 `_sys60_dg03.inc:220-245`：

```text
_ObjDgFdp        = 101
_ObjDgFdpCGd     = 0    // 地面 60 个
_ObjDgFdpCWd     = 60   // 墙 480 个（安全上限 460）
_ObjDgFdpCPly0   = 540  // 玩家光环
_ObjDgFdpCPly1   = 541  // 玩家标记
_ObjDgFdpCTool   = 542  // 道具图标 10 个
_ObjDgFdpCMax    = 552
_DgFdpGdMax = 60  _DgFdpWdMax = 480  _DgFdpWdSafeMax = 460  _DgFdpToolMax = 10
```

建树写法（可直接当模板）：

```text
@fobj.create_child(_ObjDgFdp,_ObjDgFdpCMax,0)   // = init + child.resize + disp
fobj[_ObjDgFdp].order = _ObjDgFdpOrder          // 0
fobj[_ObjDgFdp].layer = _ObjDgFdpLayer          // 0
fobj[_ObjDgFdp].wipe_copy = 1                   // 转场时跟随 copy 到 back
fobj[_ObjDgFdp].world = 0                       // ★ 整棵树进入 world[0]

// 每种部件只建一次，之后每帧只改参数
for (lc5 = 0,lc5 < _DgFdpGdMax,lc5 += 1){
    fobj[_ObjDgFdpCGd + lc5].create(ls0,0,0,0,0)   // disp=0，先不显示
    fobj[_ObjDgFdpCGd + lc5].fog_use     = lc0
    fobj[_ObjDgFdpCGd + lc5].light_no    = lc1
    fobj[_ObjDgFdpCGd + lc5].culling     = lc2
    fobj[_ObjDgFdpCGd + lc5].alpha_test  = lc3
    fobj[_ObjDgFdpCGd + lc5].alpha_blend = lc4
    fobj[_ObjDgFdpCGd + lc5].x_rep.resize(1)       // 修正坐标必须先分配
    fobj[_ObjDgFdpCGd + lc5].y_rep.resize(1)
    fobj[_ObjDgFdpCGd + lc5].f.resize(1)           // 通用数组也必须先分配
}
```

`@fobj.create_child` 是工程宏（`_sys00_sys.inc:1897`）：

```text
#macro  @fobj.create_child(@_obj,@_cnt,@_disp(0))
        fobj[@_obj].init
        fobj[@_obj].child.resize(@_cnt)
        fobj[@_obj].disp = @_disp
```

**5 个绘制状态全作统一取值**（`fd_main00.ss:100-195`）：

| 场景 | fog_use | light_no | culling | alpha_test | alpha_blend |
|---|---|---|---|---|---|
| 石壁・土壁（室内） | 1 | 0 | 1 | 1 | 0 |
| 森林・夜森・星空（室外） | 1 | -1 | 1 | 1 | 0 |

⇒ 全部是**单面、alpha 测试、不混合**的几何。这点很关键：不混合 + alpha_test 写深度 ⇒ **不依赖绘制顺序**（有 z-buffer），所以脚本完全没做前后排序。若把 `alpha_blend` 设成 1，就必须自己按距离排序了。

---

## 4. 每帧的几何生成（`#z10`）

全文最核心的部分：**每帧把 552 个 quad 重新摆一遍**。参数 `lc0=視点更新, lc1=回転＆移動, lc2=後回転２ｎｄ, lc3=メニュー周り`。

### 4.1 可见格表 A（`fd_main00.ss:988-1224`）

不做真正的视锥剔除，而是**手工预计算「本方向能看到哪些格」的偏移表**，存进全局整型数组 `A`：

```text
A[0000 + i] = dx（相对玩家格）
A[0100 + i] = dy（相对玩家格）
i = 0 .. lc20-1，顺序 = 由近到远
```

写法示例（`fd_main00.ss:1096-1103`，低视点、朝向 L、静止）：

```text
case (_DgMapWayL)  A.sets(0000,+0,+0,+0,-1,-1,-1,-1,-1,-2,-2,-2,-2,-2,-2,-2,-3,...)
                   A.sets(0100,-1,+0,+1,-2,-1,+0,+1,+2,-3,-2,-1,+0,+1,+2,+3,-4,...)
                   lc20 = @num_35
```

配对读出来是 (0,-1)(0,0)(0,+1) / (-1,-2)(-1,-1)(-1,0)(-1,+1)(-1,+2) / (-2,-3)…，即**按「深度列」从相机所在列向远处推进，每列左右各扩一格**。这是 70° 视野的保守超集（画到屏幕外的部分交给 D3D 裁剪）。

- `A.sets(起始索引, v0, v1, ...)` 是 `intlist` 的批量赋值命令（手册 6022 行），一次写 35–47 个值。
- 表长 `lc20` 随情形不同，**逐一手工调过**：

| 情形 | 低视点 | 高视点 |
|---|---|---|
| 静止 | 35 | 38 |
| 90° 转向 | 57 | 56 |
| 180° 转向（前半／后半） | 57 | 56 |
| 移动（前/后） | 46 | 47 |
| 移动（左/右） | 40 | 44 |

`fd_main00.ss:602-978` 有一大段被注释掉的 ASCII 图，就是当年手工设计这些表时用的「可见格形状草图」（每格 ■/□，横轴 -6..+6，纵轴 +6..-6）。想改视野范围，照这个格式画就行。

表有 4 个分支：`DgFdTurnAct`（转向中）、`DgFdMoveAct && DgFdMoveOk`（移动中）、否则静止；每个分支再按「当前朝向 × 下一步朝向」的 8 种组合选表。

### 4.2 清空与预置（`fd_main00.ss:1230-1245`）

```text
for (lc0 = 0,lc0 < _DgFdpGdMax,lc0 += 1){ fobj[_ObjDgFdpCGd + lc0].disp = 0 }   // 60 个地面全隐藏
lc30 = 0
for (lc0 = 0,lc0 < _DgFdpWdMax,lc0 += 1){ fobj[_ObjDgFdpCWd + lc0].disp = 0 }   // 480 个墙全隐藏
lc31 = 0
for (lc0 = 0,lc0 < _DgFdpToolMax,lc0 += 1){ fobj[...CTool + lc0].f[0] = @num_0 ; ...disp = 0 }
lc32 = 0
```

每帧 540 次 `disp` 写入是这套方案的主要开销之一，也是它敢用「重建」而不「维护」的原因：状态简单、不会残留。

### 4.3 遍历并摆放（`fd_main00.ss:1278-1937`）

```text
for (lc0 = 0, lc0 < lc20, lc0 += 1){
    lc1 = DgMapPlyPosX + A[0000 + lc0]      // 世界格 x
    lc2 = DgMapPlyPosY + A[0100 + lc0]      // 世界格 y
    if (在 20×20 地图内){
        lc3 = (_DgMapSizeW * lc2) + lc1     // 表索引
        lc4 = DgMapTblA[lc3]                // 几何位表
        lc5 = DgMapTblB[lc3]                // 道具/敌人位表
        ... 见下 ...
    }
}
```

#### (1) 地面（1292–1299）

```text
if (lc4 & 0x0000f000){
    fobj[...CGd + lc30].center_x = @num_256
    fobj[...CGd + lc30].center_y = @num_256
    fobj[...CGd + lc30].x = (@num_512 * lc1) + @num_256    // 格中心
    fobj[...CGd + lc30].z = (@num_512 * lc2) + @num_256
    fobj[...CGd + lc30].rotate_x = 2700                    // 绕 X 转 270° → 水平面
    fobj[...CGd + lc30].disp = 1
    lc30 += 1
}
```

一块 512×512 的地板，`center` = 图心、`rotate_x=2700` 把它放平；y 不赋值 ⇒ 0。

#### (2) 四面墙 & 门（1304–1363）

**同一段代码用 4 个位分支出 4 面墙**，全部 `center_x=256, center_y=0`（底边锚点）、`rotate_x=0`（立起来）：

| 位 | 面 | x | z | rotate_y | 门贴图条件 |
|---|---|---|---|---|---|
| `0x800` | 西（Ｌ） | `512*cx + 32` | `512*cy + 256` | 900 | `lc4 & 0x08` → patno 1 |
| `0x400` | 北（Ｔ） | `512*cx + 256` | `512*cy + 512-32` | 1800 | `0x04` |
| `0x200` | 东（Ｒ） | `512*cx + 512-32` | `512*cy + 256` | 2700 | `0x02` |
| `0x100` | 南（Ｂ） | `512*cx + 256` | `512*cy + 32` | 0 | `0x01` |

要点：

- **内缩 32**：墙不放在格边界上，而是内缩 32 单位。相邻两格的墙各内缩 32 ⇒ 中间形成 64 厚的「墙板」，**避免两片共面 quad 互相 Z-fighting**。
- `rotate_y` = 0/900/1800/2700 决定正面朝向格内，配合 `culling=1` 单面渲染，背面自动剔除。
- 门 = 同一块的 patno 1（门贴图），不是独立几何。
- 墙数上限由 `if (lc31 < _DgFdpWdSafeMax)`（460）保护，超出就**少画**；因为 A 表由近到远，丢的一定是远景。

#### (3) 墙角（1364–1452）

4 个位 `0x80/0x40/0x20/0x10`（左上/右上/右下/左下），每个**发 2 片 32 宽的 alpha 条**（patno 2 与 3）：

```text
if (lc4 & 0x00000080){                      // 左上角
    ... center_x=16, center_y=0
    ... x = 512*cx+16, z = 512*cy+512-32, rotate_y=1800, patno=2
    ... x = 512*cx+32, z = 512*cy+512-16, rotate_y=900,  patno=3
}
```

因为引擎的 quad 不能是三角形／斜面，**「斜角」只能用「贴图 alpha 切出斜边 + alpha_test」实现**；两片 32 宽的条互相垂直，正好补住两面墙的缝。

#### (4) 天花板（1453–1555）

按「每面墙一条」铺，`y=256`、`rotate_x=2700`（放平）、`center_x=center_y=16`、`rotate_y` 随面轮转 0/900/1800/2700，直墙用 patno 4、角用 patno 5：

| 位 | x | z | rotate_y | patno |
|---|---|---|---|---|
| 0x800 | +16 | +256 | 0 | 4 |
| 0x400 | +256 | +512-16 | 900 | 4 |
| 0x200 | +512-16 | +256 | 1800 | 4 |
| 0x100 | +256 | +16 | 2700 | 4 |
| 0x80 | +16 | +512-16 | 0 | 5 |
| 0x40 | +512-16 | +512-16 | 900 | 5 |
| 0x20 | +512-16 | +16 | 1800 | 5 |
| 0x10 | +16 | +16 | 2700 | 5 |

即：**天花板不是「每格一块」，而是「贴着每面墙各铺一条」**。四面墙的格子铺 4 条，走廊（两面墙）铺 2 条。省下的是「大厅中央那一格」——那种格子四面无墙，头顶是空的（室外楼层正好能看到背景全景，本作好几个楼层就靠这个表现森林／星空）。这是有意的取舍（也可能只是 460 片预算的妥协）。

#### (5) 地图外围墙（1556–1732）

当地图边缘 `lc1==0 / lc2==0 / lc1==W-1 / lc2==H-1` 时，在格的**外沿**再补一圈墙（patno 0；没有直墙时用角 patno 2/3 补缝），防止从地图边界看穿。这是「世界外壁」，与 (2) 的格内墙分属两套。

#### (6) 道具图标（1734–1795）

`DgMapTblB` 低 8 位 = 道具（bit0 = 显示，bit1..7 = 道具编号）：

```text
lc6 = (lc5 & 0x000000fe) >>> 1     // 道具编号（无符号右移！）
lc7 = (lc5 & 0x00000001)           // 是否显示
...
x = 512*cx + 256 ; y = 90（低视点）／180（高视点）; z = 512*cy + 256
rotate_x = 1800                    // 绕 X 翻 180° → 正面朝 -Z（正对朝北的玩家）
switch (DgMapPlyWay){ L:rotate_y=2700  T:0  R:900  B:1800 }   // ★ 再绕 Y 转到当前朝向 → 手工公告板
tr = 255 ; f[0] = 1                // 1=普通 2=玩家正踩在上面
if (fobj[_ObjDgFdm].disp == 1) { disp = 1 }   // 只在菜单展开时才显示
```

⇒ **「billboard」是用「把 rotate_y 设成玩家朝向」手工实现的**（所以引擎的 `create_billboard` 没实现也不影响本作）。`f[0]` 是「上一帧是否已转向」的状态标记，避免转向动画里重复触发补间。

### 4.4 玩家标记（`fd_main00.ss:1966-1987`）

```text
fobj[...CPly0]  x=512*px+256, y=1,   z=512*py+256, rotate_x=2700                        // 脚下光环（高视点）
fobj[...CPly1]  x=512*px+256, y=310, z=512*py+256, rotate_x=1800, rotate_y=玩家朝向     // 站立小人
```

`CPly1` 挂了 frame action 循环翻 patno（`fd_main00.ss:199-205`）：

```text
command $FaAnmPly(property $fa : frameaction,property $obj : object)
{
    lc0 = $fa.cntr.get % 700
    $obj.patno = math.linear(lc0,0,0,700,@num_09 + @num_01)   // 700ms 走完 11 格
}
```

---

## 5. 相机与移动演出

### 5.1 静止时的相机（`fd_main00.ss:2055-2087`）

```text
// 低视点（第一人称）—— 截图就是这个
lc0 = 512 * DgMapPlyPosX + 256
lc1 = 512 * DgMapPlyPosY + 256
world[0].set_camera_eye(lc0, 80, lc1)        // 眼高 80
switch (DgMapPlyWay){ L: lc0 -= 1000   T: lc1 += 1000   R: lc0 += 1000   B: lc1 -= 1000 }
world[0].set_camera_pint(lc0, 80, lc1)       // 注视点 = 前方 1000 处，同高
world[0].set_camera_up(0,1,0)
world[0].camera_view_angle = 700             // 70.0°

// 高视点（第三人称俯视）
world[0].set_camera_pint(512*px+256, 200, 512*py+256)          // 注视点抬到 200
switch (way){ L: lc0 += 700   T: lc1 -= 700   R: lc0 -= 700   B: lc1 += 700 }
world[0].set_camera_eye(lc0, 500, lc1)                         // 眼高 500，退后 700
world[0].camera_view_angle = 450                               // 45.0°
```

| | 低视点 | 高视点 |
|---|---|---|
| eye y | 80 | 500 |
| pint y | 80 | 200 |
| eye 与 pint 距离 | 1000 | 700 |
| 视野角 | 70.0° | 45.0° |
| 雾 near–far | 600–2300（石/土）／1900–2300（森）／1500–2300（夜森） | 1300–3000／2600–3000／2200–3000 |

> 低视点 eye 高度 80 / 墙高 256 ≈ 0.31，相当于「眼高约 1.5 m、层高约 4.8 m」的地下城比例（视觉上确实很「挑高」）。

### 5.2 转向（低视点）：摇 pint（`fd_main01.ss:1162-1220`）

90° 转向只做一次补间：eye 不动，pint 从「正前」摆到「侧前」。

```text
case (_DgMapWayL)                                  // 玩家朝 T 时向左转
    switch (DgMapPlyWay){ case T: lc0 -= 1000 }    // 目标 (x-1000, z)
    world[0].camera_pint_x_eve.set(lc0,DgFdSpdTurn,0,0)
    world[0].camera_pint_z_eve.set(lc1,DgFdSpdTurn,0,0)
```

`DgFdSpdTurn` = 300 ms（普通）／200 ms（高速）／0（瞬时）。

### 5.3 转向（高视点）：绕 pint 公转（`fd_main01.ss:1221-1269`）

```text
world[0].set_camera_eve_xz_rotate(lc0,lc1,DgFdSpdTurn,0,0)
```

一次性让 eye 绕 pint 在 XZ 平面转 90°（内部是 eye 的极坐标插值），比自己算 sin/cos 省事。参数：`(目标x, 目标z, 时间ms, 重复, 速度模式)`。

### 5.4 180° 转向 = 两段 90° + 中途重建几何（`fd_main01.ss:1191-1219`）

线性插值的 pint 走 180° 会穿过 eye（矩阵退化），所以拆两段：

```text
// 前半：pint 摆到侧面（90°）
switch (DgMapPlyWay){ case T: lc0 += 1000 }        // 朝 T 转身 → 先转到 +X
camera_pint_*_eve.set(..., DgFdSpdTurn)
@DgFd_TimeWait(DgFdSpdTurn,@false)                 // 等 300ms
@DgFd_DrawFd(@false,@true,@true,@false)            // ★ lc2=@true → 用「後回転２ｎｄ」的可见表重建
// 后半：pint 摆到反方向（再 90°）
switch (DgMapPlyWay){ case T: lc1 -= 1000 }        // → -Z
camera_pint_*_eve.set(..., DgFdSpdTurn)
```

`lc2 = @true`（第 3 参数）就是**「後回転２ｎｄ」**：转过 90° 后原本在背后的墙进入视野，必须换另一张可见格表重算几何，否则会看到空洞。`fd_main00.ss:1011-1040` 就是这半段的选表逻辑（`if (lc12 == @false) ... elseif (lc12 == @true) ...`）。

### 5.5 移动（`fd_main01.ss:1272-1314`）

```text
// 低视点：eye 与 pint 同步平移
world[0].camera_eye_x_eve.set(lc0,DgFdSpdMove,0,0)
world[0].camera_eye_z_eve.set(lc1,DgFdSpdMove,0,0)
switch (way){ ... lc0 -= 1000 ... }                // pint 仍在前方 1000
world[0].camera_pint_x_eve.set(lc0,DgFdSpdMove,0,0)
world[0].camera_pint_z_eve.set(lc1,DgFdSpdMove,0,0)
```

`DgFdSpdMove` = 350／200／0 ms。撞墙（`DgFdMoveOk == @false`）时也走同一段代码 ⇒ 表现为「向前顶一下再弹回」，同时播 `DG_FD_WALL00`。

### 5.6 转向时被「顺带」动的东西（`fd_main01.ss:1088-1110, 1320-1335`）

- 道具图标：`rotate_y` 先 +900，再用 `rotate_y_eve.set(lc1+1800, ...)` 转回来 —— 它们是手工公告板，玩家转身后要重新面向玩家。
- 玩家小人：`y_rep_eve[0].turn(0,-30,...)` 做一个小跳（转 90° 颠一下，转 180° 幅度更大）。

---

## 6. 雾、背景全景、光照

### 6.1 雾（`fd_main00.ss:469-536, 980-1090`）

`__fog_near / __fog_far / __fog_name / __fog_x` 是**引擎内置的全局雾参数**（带 `__` 前缀，脚本里只有赋值没有定义，手册也未收录）：

| 参数 | 含义（观察值） |
|---|---|
| `__fog_near` / `__fog_far` | 线性雾起止距离（世界单位），按楼层设置 |
| `__fog_name` | 雾色参考图（与背景全景同名的 g00） |
| `__fog_x`（+ `__fog_x_eve`） | 雾在屏幕空间的横向偏移，转向时与背景同步卷动 |
| 对象侧 `.fog_use = 1` | 该 quad 是否吃雾 |

每层楼一套（`fd_main00.ss:470-487`）：

```text
case (_DgFloor01)  __fog_near = 600  __fog_far = 2300   // 石壁
case (_DgFloor04)  __fog_near = 1900 __fog_far = 2300   // 森林
case (_DgFloor05)  __fog_near = 1500 __fog_far = 2300   // 夜森
```

**雾在这里同时充当「远景裁切」**：`__fog_far = 2300` 约 4.5 格，所以 A 表虽然列到 5–7 格，画面早被雾吃掉 —— 这解释了截图里走廊尽头是一片发白，而不是看见墙。

### 6.2 背景全景（`fd_main00.ss:39-69`、`fd_main01.ss:1028-1082`）

`fobj[100]` 是两张**同样内容、左右并排 2048** 的背景图（`x=0` 与 `x=2048`），转向时两张一起平移 `x_rep[0] ±512`（转 90°），越界回卷 2048：

```text
lc1 = fobj[_ObjDgFdbCBg0].x_rep[0]
if (0 < (lc1 + 512)){ lc1 -= 2048 }                 // 回卷
fobj[...CBg0].x_rep_eve[0].set(lc1 + 512, DgFdSpdTurn, 0, 0)
fobj[...CBg1].x_rep_eve[0].set(lc1 + 512, DgFdSpdTurn, 0, 0)
__fog_x = lc1 ; __fog_x_eve.set(lc1 + 512, ...)     // 雾跟着走
```

⇒ 一个 **宽 2048 的假全景**（每 90° = 512 px，正好 4 个 90° 位拼满 360°；高度即屏幕高 720），配合「没有天花板的格子可以看穿」+ 雾，做出「走廊尽头是室外光源」的错觉。**这是本作最省的做法，也是最值得抄的技巧。**

### 6.3 光照

`light_no` 在 `gameexe.ini` 里没有任何配置（`#WORLD.CNT` 是唯一 3D 相关项），可推断光照表是引擎内建：`0` = 默认光（室内），`-1` = 不用光照（室外森林／星空）。

---

## 7. 地图数据：表 A / 表 B

`_sys60_dg02.inc:114-130` 直接给了位布局：

```text
// テーブルＡ（32bit，每格一个 D[0100 + 20*y + x]）
// ++++ ---- ++++ ---- ++++ ---- ++++ ----
// 0000 0000 0000 0000 0000 0000 0000 0000
//                                    ++++ 扉        bit 0-3    B=0x01 R=0x02 T=0x04 L=0x08
//                               ++++ 角             bit 4-7    LB=0x10 RB=0x20 RT=0x40 LT=0x80
//                          ++++ 壁                  bit 8-11   B=0x100 R=0x200 T=0x400 L=0x800
//                     ++++ 地面                     bit 12-15  有無=0x1000
//           ++++ ++++ 扉鍵（有無:4、表示:4）        bit 16-23
// ++++ ++++ 矢印（有無:4、表示:4）                  bit 24-31
//
// テーブルＢ（32bit）
//                               ++++ ++++ ツール（有無:7、表示:1）   bit 0-7
//                          ++++ 敵分布（地域:4）                     bit 8-11
```

写入用宏（注意它**同时写相邻两格**，因为一面墙属于两格）：

```text
@DgMapTbl_SetGd(x,y,@true)                          // 地面
@DgMapTbl_SetWd(x,y,_DgMapWayL,@true,@false)        // 西侧墙（无门）
@DgMapTbl_SetWd(x,y,_DgMapWayT,@true,@true)         // 北侧门
```

`SetWd` 会：① 清／设本格与邻格的 wall 位；② 重扫周围 9 格，**自动重算 4 个角位**；③ 门位与墙位成对更新。也就是说**角位是派生的，不要手写**。

运行时读表（`fd_main01.ss:334-359`）：

```text
lc0 = (_DgMapSizeW * DgMapPlyPosY) + DgMapPlyPosX
lc1 = DgMapTblA[lc0]
switch (DgMapPlyWay){                    // ★ 把「绝对方位位」翻译成「相对玩家的前/左/右/后」
case (_DgMapWayL)  DgFdWallL = ((lc1 & 0x00000100) != 0)  DgFdWallT = ((lc1 & 0x00000800) != 0)  ...
case (_DgMapWayT)  DgFdWallL = ((lc1 & 0x00000800) != 0)  ...
}
```

朝向 L 时「玩家的左边」= 世界南（0x100）、「前」= 世界西（0x800）—— 这就是那张重映射表的含义。

---

## 8. 语法要点与坑（Siglus 语言侧）

这些写法在 3D 部分反复出现，绕不开：

| 写法 | 含义 |
|---|---|
| `#z00` … `#z99` | 场景脚本入口标号；`farcall(文件名, 标号, 参数...)` 调用，参数按 `lc0,lc1,...` 传入，`return (值)` 返回 |
| `lc0..lc49` / `ls0..ls49` | 调用内局部变量（整型／字符串），由 `_sys00_sys.inc` 用 `#define lc0 @lc0` 起的名 |
| `A[] D[] E[] G[]` | 全局整型数组（A=通用/地图编辑、D=地图、E=菜单、G=全局标志）；本作用 `D[0100+…]` 存表 A |
| `@xxx` | 预处理宏／常量（`@true`=1, `@false`=0, `@null`=0x7fffffff） |
| `@num_256` | 工程约定的整数字面量写法（`#define @num_ 0`，展开成 `0256`）。作用是确保按整数解析，并与 `@num_-1` 一起构成一种「无符号感」的写法 |
| `{_` | `#define {_ if (1){`，纯用来造一个「作用域块」，让局部变量/宏展开合法 |
| switch 无 break | **Siglus 的 switch 是贯穿（fallthrough）的**，本作大量利用它做表驱动：`case A: x=1  case B: y=2` 会顺序执行 |
| `++` / `--` | `#define ++ += 1`、`#define -- -= 1`（前缀式文本替换，别当 C 用） |
| `>>>` | 无符号右移（`(lc5 & 0xfe) >>> 1`） |
| `fobj` / `bobj` | `#define fobj @fobj` → `front.object`；`fobj[101][3]` 实际是 `front.object[101].child[3]`（靠 `#define ][ ].@cobj[` 做 token 拼接） |
| `_ObjDgFdpC` 这类宏 | `#define __ObjDgFdpC 0`、`#define _ObjDgFdpC __ObjDgFdp][__ObjDgFdpC`，于是 `fobj[_ObjDgFdpCGd + 3]` = `front.object[101].child[0+3]` |
| `intlist.sets(idx, v0, v1, …)` | 批量写数组（手册 6022） |
| `math.linear(t, t0,v0, t1,v1)` | 两点线性插值（越界会外插！） |
| `math.timetable(t, rep, v0, [t0,t1,v1,mode], …)` | 多段补间，mode `0`=匀速 `1`=加速 `2`=减速（本作满地的 `,2]` 就是减速） |
| `%` | 取模**保留符号**（C 语义）：`-50 % 1500 == -50`，所以代码里要先 `if (v < 0) v = 1500 - (-v % 1500)` |
| `disp` 语句 | 提交一帧（`@skip.next → disp` 的循环就是逐帧动画） |

**3D 专属的坑**：

1. `create(名, disp, x, y, patno)` —— 第 2 个参数是 disp，误当 patno 写会得到「明明 patno 对了却不显示」。
2. 改 `x_rep` / `y_rep` / `f` **前必须 `.resize(n)`**，否则越界（引擎不报错，静默失效）。
3. 父对象 `disp=0` 会连带藏掉所有子对象；`create_child` 的 `disp` 默认 0，忘了置 1 就是「全黑」。
4. `rotate_x=1800`（上下翻转）+ `rotate_y=朝向` 才是面向玩家的公告板；只写 `rotate_y` 会看到倒立的图标。
5. `camera_eye` 与 `camera_pint` **不能重合**（矩阵退化）。
6. quad 是**单面**的（`culling=1`）：贴图正面朝哪边由 `rotate_*` 决定，摆反了就是「透视看穿」。
7. patno 上限由图集决定（`dg_fdp_wd0xx` 是 0–5），越界时按 `#DEBUG_ERROR_PATNO_OUT_OF_RANGE` 的设定决定是否报错。

---

## 9. 复刻骨架：自己摆一个 3D 房间

```text
// gameexe.ini 需有 #WORLD.CNT >= 1、#OBJECT.CNT > 50
#z00
    // 1) 建一棵 3D 对象树
    fobj[50].init
    fobj[50].disp = 1
    fobj[50].world = 0                      // ★ 整棵树进入 world[0]
    fobj[50].child.resize(3)

    // 2) 地面：512×512 的图，放平
    fobj[50][0].create("dg_fdp_gd010", 0, 0, 0, 0)
    fobj[50][0].center_x = 256  fobj[50][0].center_y = 256
    fobj[50][0].x = 256  fobj[50][0].y = 0  fobj[50][0].z = 256
    fobj[50][0].rotate_x = 2700
    fobj[50][0].fog_use = 1  fobj[50][0].culling = 1  fobj[50][0].alpha_test = 1
    fobj[50][0].disp = 1

    // 3) 北墙：底边锚点 + 绕 Y 转 180°
    fobj[50][1].create("dg_fdp_wd010", 0, 0, 0, 0)
    fobj[50][1].center_x = 256  fobj[50][1].center_y = 0
    fobj[50][1].x = 256  fobj[50][1].y = 0  fobj[50][1].z = 512 - 32
    fobj[50][1].rotate_y = 1800
    fobj[50][1].fog_use = 1  fobj[50][1].culling = 1  fobj[50][1].alpha_test = 1
    fobj[50][1].disp = 1

    // 4) 天花板：放平在 y=256
    fobj[50][2].create("dg_fdp_wd010", 0, 0, 0, 0)
    fobj[50][2].patno = 4
    fobj[50][2].center_x = 16  fobj[50][2].center_y = 16
    fobj[50][2].x = 256  fobj[50][2].y = 256  fobj[50][2].z = 512 - 16
    fobj[50][2].rotate_x = 2700  fobj[50][2].rotate_y = 900
    fobj[50][2].fog_use = 1  fobj[50][2].culling = 1  fobj[50][2].alpha_test = 1
    fobj[50][2].disp = 1

    // 5) 相机：eye 在 (256,80,256)，看向北
    world[0].set_camera_eye(256, 80, 256)
    world[0].set_camera_pint(256, 80, 256 + 1000)
    world[0].set_camera_up(0, 1, 0)
    world[0].camera_view_angle = 700

    // 6) 雾
    __fog_near = 600
    __fog_far  = 2300

    frame                                   // 停止，交还控制权
return
```

想做「镜头移动」只要动 `world[0].camera_*`（或 `*_eve.set(值, ms, 重复, 速度)`）；想做「东西飞出来」就动 `fobj[50][n].x/y/z` / `rotate_*` / `scale_*`（都有 `_eve` 版本）。

---

## 10. 与手册的差异 / 未文档化 API 清单

| API / 行为 | 手册说法 | 实际情况（本作证据） |
|---|---|---|
| `world` | 「未実装」 | 完全可用：`camera_*`、`set_camera_*`、`set_camera_eve_xz_rotate` 全工作 |
| 3D 对象 | 只有 `create_mesh`（.x）/ `create_billboard` | **普通 `create()` + `world=0` 即可**（手册完全没提） |
| `fog_use / light_no / culling / alpha_test / alpha_blend` | 只在类型表里列了名字，无说明 | 见 §3 的取值表 |
| `object.f`（汎用フラグ） | 「自由使用」 | 确认：每对象整型暂存，本作用来记「上一帧状态」 |
| `object.child` 的 world / rotate 继承 | 「不继承 world」「旋转未实装」 | 子对象沿用父 world；子对象 `rotate_*` 是**绝对值**（不叠加父旋转），但 `x/y/z`、`tr`、`disp`、`order` 是叠加／相乘 |
| `__fog_near / __fog_far / __fog_name / __fog_x` | 无记载 | 引擎内置全局；本作用来按楼层配雾、转向时卷动雾 |
| `add_hints`（3D 拾取） | 有列名无说明 | 本作启用后注释掉了（`fd_main00.ss:224`），推测 3D 鼠标判定不稳 |
| `create_mesh` / `create_billboard` | 「未実装」 | 全作未使用，且包内没有 .x 文件 ⇒ 基本可断定没实装 |
| `set_child_sort_type_default / _test` | 有列名无说明 | 本作未用 ⇒ 3D 靠 z-buffer，不做软件排序 |

---

## 11. 附录：其它 3D 相关语法（本作未使用，但引擎支持）

### 11.1 3D 旋转／翻页转场（wipe 类型 300／301）

引擎的 wipe 自带一种「把整个画面当成一张 3D 平面来转」的转场，和本文的 quad 管线是同一套投影：

```text
wipe(300, 1000, 0, [1, 450, 0], with_low_order = 1)
        │    │    │   │  │   │
        │    │    │   │  │   └ Op2: 0=通常 1=仅入场 2=仅出场（300 特有）
        │    │    │   │  └─── Op1: 视野角（0.1 度；100～1500，常用 300～450）
        │    │    │   └───── Op0: 0=顺时针 1=逆时针
        │    │    └─────── 重复次数
        │    └──────────── 时间 ms
        └───────────────── 300=旋转　301=翻页
```

- `with_low_order=1` 让「游戏画面」跟着一起转；否则只有 excall 层（系统 UI）在动。
- 300 号的前半段「旧图消失」、后半段「新图出现」，可用 Op2 只跑一半（速度减半，不改时间）。
- 本作没有用过 300/301（全脚本搜索 `wipe(30x` 无命中），迷宫转场用的是 `@WIPE` + 全屏黑对象。

### 11.2 运行时创建／销毁世界

```text
world.create_world($no)      // worldlist 命令：创建世界，返回编号
world.destroy_world($no)     // 销毁
world[$no].init              // 初始化
```

本作直接在 `gameexe.ini` 里预分配 `#WORLD.CNT=4` 并用 `world[0]`，没有动态创建。

### 11.3 手册记载但本作未走的 3D 路径

| API | 说明 | 本作替代方案 |
|---|---|---|
| `create_mesh("xxx.x")` | 读 .x 网格（可带蒙皮／动画）。需在 exe 目录下建 `x\` 放模型与贴图 | 用图片 quad 拼格子 |
| `create_billboard("img")` | 2D 图立在 3D 空间且始终面向相机 | `rotate_y = 玩家朝向`（§4.3(6)） |
| `object.add_hints()` | 3D 对象的鼠标拾取提示 | 注释掉（`fd_main00.ss:224`） |
| `object.set_child_sort_type_default/test` | 子对象排序策略（手册无说明） | 不用：`alpha_test` + 深度缓冲已足够 |

---

## 12. 待验证 / 可继续挖的点

1. **g00 容器格式**（本作 3D 图集 0–5 pattern 的尺寸/偏移）。解出 pattern 表就能确认「墙 512×256、角 32×256、天花 512×512」这些推断，并解释 §4.3(4) 里 `center_x=16` 的偏移。
2. `__fog_name` 到底怎么用（取平均色？还是作为雾的贴图？）。
3. `light_no` 的光照表在哪（gameexe.ini 无配置，可能在引擎资源里）。
4. `set_camera_eve_xz_rotate` 的 `rep` / `speed` 参数语义（本作一律传 0,0）。
5. 若要做「大厅」，需要补 patno 4 的天花板覆盖策略（现在四面无墙的格子没有天花板）。

---

*本文行号对应 output_20261116_153438_602260200 内的 Shift-JIS 源文件；引用代码为原文（含其变量命名），未做改写。*
