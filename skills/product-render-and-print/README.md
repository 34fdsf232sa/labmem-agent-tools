# Product Render & Print Automation (`product-render-and-print`)

面向机械件与工业设计产物的无头 CAD 转换、Blender 5.x 棚拍/转台渲染与 3D 打印切片自动化脚本集。

## 脚本说明

| 脚本 | 功能 | 依赖 / 运行环境 |
| --- | --- | --- |
| [`scripts/step_to_glb.py`](scripts/step_to_glb.py) | 使用 `cascadio` 将 `.step`/`.stp` B-rep 模型按公差离散为保留实体名称与颜色的 `.glb` | `uv run --with cascadio==0.1.1 --with numpy==2.3.4` |
| [`scripts/product_render.py`](scripts/product_render.py) | Blender 5.x 无头棚拍静帧与多角度转台渲染，支持 `Cycles`/`EEVEE`、多种材质预设（`brushed_aluminum`、`anodized`、`abs_matte`、`chrome` 等）与透底/工作室背景 | Blender (`blender -b --factory-startup --python ...`) |
| [`scripts/make_test_part.py`](scripts/make_test_part.py) | 在 Blender 内生成带倒角与接口开槽的测试壳体 STL（mm 单位）用于快速验证流水线 | Blender |
| [`scripts/slice_model.py`](scripts/slice_model.py) | 展平 OrcaSlicer / Bambu Studio 的系统 `inherits` 预设链并无头切片输出 G-code / `.gcode.3mf` 与 JSON 耗材/耗时摘要 | Python + OrcaSlicer / Bambu Studio CLI |

## 用法示例

```powershell
# 1. STEP 转 GLB
uv run --no-project --python 3.11 --with cascadio==0.1.1 --with numpy==2.3.4 `
    python skills/product-render-and-print/scripts/step_to_glb.py part.step part.glb --tol 0.05

# 2. Blender 无头棚拍渲染
blender -b --factory-startup --python skills/product-render-and-print/scripts/product_render.py -- `
    --input part.glb --output shot.png --material brushed_aluminum --background studio --res 1600x1200

# 3. 切片预估（需本机安装 OrcaSlicer 或 Bambu Studio）
python skills/product-render-and-print/scripts/slice_model.py --slicer orca --model part.stl --out outdir `
    --machine "Bambu Lab P1S 0.4 nozzle" --process "0.20mm Standard @BBL X1C" --filament "Bambu PLA Basic @BBL X1C"
```
