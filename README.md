# 本地协作字幕编辑器

一套无第三方依赖的本地双目录协作编辑器。馆内目录同时保存公开台词与私有旁注；合作社目录和交换包只包含经过白名单导出的公开数据。

## 选定的撤销权方案

采用题目中的第二种方案：

> **交付时给合作社分出一条自主的公开编辑史。**

具体权限是：

- 合作社端可以在断线时编辑、`undo`、`redo` **本人的公开操作**，这些操作有独立的 `PUB-C-####` 编号。
- 已交付公开分支的撤回权归合作社分支：它可用 `withdraw-delivered` 追加一笔新的合作社公开撤回；历史不会被馆内远程抹掉。
- 馆内对**尚未交付**的混合笔可以整笔撤销，公开字句和私有旁注在一次本地裁定中一起回退。
- 混合笔的公开半笔一旦交付并确认，馆内不能再把整笔事务从共同历史中抹除。馆内撤混合笔时：
  - 私有半笔在馆内撤销；
  - 同时生成一笔**新的、独立编号的公开订正提案**；
  - 该提案回到合作社端，按最后确认的共同公开底稿做三方合并。
- 合并始终只看公开锚点和公开字符区间，不读取、不导出私有旁注或其全文偏移。

这保留了合作社离线撤销/重做的确定性；代价是馆内已交付混合笔不再有跨边界的原子整笔撤销，只能做公开订正。

## 一键验证

```bash
bash ./demo.sh
```

它会运行：

1. 25 个单元测试（11 个协作编辑器回归 + 14 个教室提示/回执）；
2. 协作编辑器 37 项内置端到端断言，生成在 `demo-run/`；
3. 独立进程的协作 CLI 场景，生成在 `cli-run/`；
4. 教室窗口 84 项内置断言（含三个委员工况的真实 HTTP 走查），生成在 `classroom-run/CLASSROOM-REPORT.md`；
5. 独立进程的教室 CLI + HTTP 场景（真实起服务、curl/urllib 走三工况与两种暂缓例），生成在 `classroom-cli-run/`。

只运行教室端到端场景：

```bash
python3 -m collab_editor classroom-demo --root ./classroom-run
cat ./classroom-run/CLASSROOM-REPORT.md
```

只运行教室独立进程流程：

```bash
bash examples/classroom_scenario.sh ./classroom-cli-run 8137
```

启动可由委员亲手操作的界面（可折返分段阅读 + 值班核查 + 本组结单三个页签）：

```bash
python3 -m collab_editor classroom serve --root ./classroom-cli-run --port 8137
# 浏览器打开 http://127.0.0.1:8137/
```

只运行原协作编辑器内置场景：

```bash
python3 -m collab_editor demo --root ./demo-run
cat ./demo-run/DEMO-REPORT.md
```

只运行两条同文句的真实 CLI 流程：

```bash
bash examples/scenario.sh ./cli-run
```

## 目录与信任边界

```text
museum/
  collab.json
  doc.json                 # 公开锚点和公开文本
  history.json             # 公开史
  public.txt               # 可发出的公开稿
  outbox/                  # 白名单公开包
  reports/                 # 公开合并答复
  conflicts/               # 公开冲突单
  private/                 # 0700
    private.json           # 旁注、全文位置、内部 MX/PV 序号和混合事务映射

coop/
  collab.json
  doc.json
  history.json             # 交付后自主的公开史
  stacks.json              # 本人 undo/redo 栈，只含公开 span
  undo-policy.json
  outbox/ reports/ conflicts/

exchange/
  *.json                   # 双方实际交换的公开包/答复
```

真正不能给对方读的是 `museum/private/`。合作社目录、`exchange/`、馆内 `outbox/`、公开报告和冲突单都可接受隐私扫描：

```bash
python3 -m collab_editor audit \
  --external ./cli-run/coop \
  --external ./cli-run/exchange \
  --external ./cli-run/museum/outbox \
  --canary '你的私有旁注特征串'
```

## 两条同文句的操作方式

初始化时给两句相同文字分配不同的稳定公开锚点，例如 `A1`、`A2`。因此“改第二句”不会因为字符串相同而误中第一句；私有旁注挂在 `A1` 上，也不会用会漂移的绝对全文偏移去改写公开稿。

```bash
./collab init --root /tmp/page/museum --role museum --author museum \
  --anchor 'A1=潮水退回桥下。' \
  --anchor 'A2=潮水退回桥下。'

./collab deliver --from /tmp/page/museum --to /tmp/page/coop \
  --packet /tmp/exchange/delivery.json

./collab edit --root /tmp/page/coop --anchor A2 \
  --old '潮水退回桥下。' --text '潮水漫过桥下。'
./collab undo --root /tmp/page/coop
./collab redo --root /tmp/page/coop
./collab push --root /tmp/page/coop --out /tmp/exchange/coop.json

./collab note --root /tmp/page/museum --anchor A1 \
  --text '私有双关考证，不能出门'
./collab merge --root /tmp/page/museum \
  --packet /tmp/exchange/coop.json \
  --answer-out /tmp/exchange/answer.json
```

合并答复中的 `affected_locations` 只包含公开锚点和锚点内字符位置，例如：

```json
{
  "anchor": "A2",
  "base_start": 2,
  "base_end": 4,
  "before": "退回",
  "after": "漫过"
}
```

随后馆内可在旁注所属的同一公开锚点 `A1` 改一个字：

```bash
./collab edit --root /tmp/page/museum --anchor A1 \
  --old '潮水退回桥下。' --text '潮光退回桥下。'
./collab push --root /tmp/page/museum --peer coop \
  --out /tmp/exchange/museum.json
./collab merge --root /tmp/page/coop --packet /tmp/exchange/museum.json
```

该答复只会指出 `A1` 的一处公开 hunk；私有注不会变成第二个位置，也不会制造公共冲突。

## 同一行被双方各自切开

初始公开锚点 `L1 = 一二三四五六七八`，双方离线分别在第 2、5 个字符处插入换行：

```text
共同底稿：一二三四五六七八
馆内切点：一二 / 三四五六七八
合作切点：一二三四五 / 六七八
合并结果：一二
          三四五
          六七八
```

合并器以最后确认的共同公开底稿为 base 做三方 span 合并。不同偏移的切点会同时保留；完全相同的切点和相同插入会幂等合并；同一点插入不同文本或重叠替换会生成一张公开冲突单，指出唯一的锚点和字符区间。

冲突单位于 `conflicts/CF-####.json` 和 `.txt`，可选择：

```bash
./collab resolve --root <workspace> --conflict CF-0001 --choice ours
./collab resolve --root <workspace> --conflict CF-0001 --choice theirs
```

## 混合修改

```python
from collab_editor import Workspace

museum = Workspace("./museum")
result = museum.mixed_edit(
    "A1",
    "新的公开句子",
    "新的私有旁注或对原旁注的修订",
    old="旧的公开句子",
    note_id="NT-0001",       # 可选：修订既有旁注
)

# 未交付：整笔撤销。
museum.undo_mixed(result["internal_id"])
```

若公开半笔已经交付并确认，再次调用 `undo_mixed` 会返回：

```json
{
  "policy": "public-correction-proposed",
  "public_correction": {
    "kind": "correction",
    "corrects": "PUB-M-0001"
  }
}
```

外部包经过 `privacy.public_op_view()` 白名单构造，不会复制内部对象，因此不会带出：

- `MX-####` / `PV-####` 内部编号；
- 旁注正文或 `annotations` 字段；
- `full_text_start` / `full_text_end`；
- `internal_seq`、纯私有操作次数或私有计数；
- 馆内混合事务到公开操作的映射。

公开编号只数公开变化；纯私有注不占用、不断开公开编号。

## 主要模块

- `collab_editor/document.py`：稳定锚点公开文档和 span 编辑。
- `collab_editor/merge.py`：只依赖公开 base/local/remote 的三方合并。
- `collab_editor/workspace.py`：目录存储、undo/redo、交付、包、确认、冲突和混合事务策略。
- `collab_editor/privacy.py`：白名单导出与泄漏扫描。
- `collab_editor/demo.py`：题目场景的可执行断言。
- `tests/test_collab_editor.py`：回归测试。

## 非目标

这是本地文件协作原型，不提供实时 CRDT 协同、服务端鉴权或恶意同机用户隔离。若要把目录边界变成操作系统级保密边界，应以另一个低权限用户运行合作社端，只通过权限受限的 `exchange/` 交换包，并且不要共享整个馆内目录。

---

## 教室提示窗口与合成通行回执

在原有字幕交接入口（`collab` 命令与 `collab_editor.workspace`）之外，另设一条**教室提示窗口**支线：馆方签发的提示由若干**具名字幕段**组成，签件写明哪些段必须合看才成一句指令、排列次序和获准使用的班级；实际送到每块屏的公开段、次序与签收版本，全部从**旧交稿**和**签收记录**核查。中间被撤下的替换句只留在交接链历史里，不计入最后那次交接。

本题任选的显示办法是第二种——**可折返的分段阅读界面**（`segmented-rewind`）：

- 屏台一次只投影一个受控段，配「第 k 段，尚未读完 / 已读，可折返复查」说明和「本段只是合看指令的一段，不是完整指令」提示；
- 可任意折返看旧段，但「我已读完本段」与依序确认受次序约束，通行按钮只在**同一会话**把全部必需段读齐、当前界面生成读毕凭据后开放；
- 小屏（示例档案 `page_chars=5`、`max_pages=2`、`full_screen_chars=8`）容不下 9 字整句一屏，但两段各 4/5 字可逐段呈现、长段还能翻页，因此三工况里的「仅能两页展示且截止宽裕的小屏」可以走通；
- 重连或段码更新时，会话把已读段的 `(段码, 次序, 文本哈希, 签件封印, 交件)` 与该屏**当前有效交件**重新比对：同版重发可复核续用；同位置换段/换版则旧读标记为失效，必须按当前交件重读，**两个版本绝不拼接**。

### 规则矩阵（全部由测试与 84 项断言锁定）

| 工况 | 系统行为 |
| --- | --- |
| 两段「灯亮请等」+「到绿牌才进」实送同屏、班别获准、未过截止、逐段读完 | 教具出具**一张**合成通行回执 `PASS-####`，含整句原文、签件/交件/签收来源与封印；重复提交同凭据幂等返回同一回执 |
| 真正送达的只有「灯亮请等」（`HO-5001`） | 核查报缺 `SEG-GREEN`；界面不生成读毕凭据；教具以 `missing-segments` 搁下，屏台不亮任何像完整指令的半句 |
| 两段齐全且读完，但预约表把来客归到许可外组（如 `C9Z`） | 凭据有效仍以 `class-not-authorized` 搁下 |
| 超过 `practice_deadline` | `practice-deadline-expired` 搁下（截止边界可用 `--at` 注入时钟验证） |
| 馆方撤签签件 / 被新版 `supersedes` | `instruction-not-applicable` 搁下 |
| 读第一段后另送同位置替换字幕（新版签件 + 新交件 + 新段码） | 重连复核 `bundle_status=changed`、旧段入 `stale_reads`；旧会话申请被拒；刷新后按新版重读，最终回执只引用新交件，不含旧句与旧交件号 |
| 上一轮/旧场回执 | 绑定旧 `visit_id/round_id` 与旧截止；当前时刻复用旧凭据只会因过期被拒，只可解释旧场 |
| 外部查看 | `external-export` / `/api/group/<class>` 只投影该班**当前适用的授权签件**与**属于本组的回执**；其他班别、值班交接链、撤下替换均不外露，并过隐私扫描 |

每次教具判定都写 `decisions/WD-####.json` 与 `issuance-log.jsonl`（`issued` / `withheld` / `already-issued` 及原因码）；只有成功才在 `receipts/` 产生 `PASS-####.json`。

### 目录与模块

```text
<classroom-root>/
  classroom.json            #  schema 与单调序号/order_seq 计数器
  manifests/PM-*.json       # 馆方签件（写一次，带 seal；含合看分组/次序/授权班）
  revocations/REV-*.json    # 馆方撤签记录（签件本身不改写）
  screens/SCR-*.json       # 屏档案：普通屏 / 两页小屏与页宽、一屏容限
  visitors/VIS-*.json       # 本次来访者：授权班别、轮次、练习截止时刻
  handoffs/HO-*.json        # 旧交稿：实送段、段码、文本哈希、manifest_match、withdrawn
  signoffs/SO-*.json        # 签收记录：逐段 complete/readable 与哈希
  sessions/SES-*.json       # 阅读会话：绑定 bundle 指纹、逐段读凭据、事件流
  credentials/CR-*.json    # 当前界面确认读毕的凭据（带 credential_seal）
  receipts/PASS-*.json     # 合成通行回执（带 receipt_seal，每组每轮至多一张）
  decisions/WD-*.json       # 教具每次判定（含搁下原因）
  audit/screen-*-latest.json
  exports/                  # 外部授权视图
```

- `collab_editor/classroom.py`：无第三方依赖的文件型领域引擎（签件封印、交接链核查、值班审计、会话/凭据、教具发回执、外部投影）。
- `collab_editor/classroom_cli.py`：`collab classroom ...` 子命令（`init / manifest-issue / manifest-revoke / screen-add / visitor-add / handoff-add / handoff-withdraw / signoff-add / audit / session-start / segment-open / segment-read / session-resume / session-refresh / session-complete / issue / receipt-show / group-records / external-export / serve / demo`）。
- `collab_editor/classroom_web.py` + `collab_editor/web/classroom.html`：标准库 HTTP 服务与单页界面（屏台阅读 / 值班核查 / 本组结单三个页签），API 与 CLI 共用同一引擎。
- `collab_editor/classroom_demo.py`：84 项断言的可执行核验，内含真实 socket 的 HTTP 三工况走查，产出 `CLASSROOM-DEMO-REPORT.json` 与 `CLASSROOM-REPORT.md`。
- `tests/test_classroom.py`：14 个回归测试（规则矩阵、封印篡改、截止边界、换段不拼接、持久化重连、CLI 全流程、HTTP 全流程）。

### 亲手走一遍示例

```bash
# 任课人自拟试用数据（JSON 签件规格）
cat > /tmp/manifest.json <<'JSON'
{
  "manifest_id": "PM-DEMO", "signer": "museum-guidance",
  "authorized_classes": ["C1"],
  "instructions": [{
    "instruction_id": "INSTR-1",
    "segments": [
      {"segment_id": "SEG-LIGHT", "order": 1, "text": "灯亮请等"},
      {"segment_id": "SEG-GREEN", "order": 2, "text": "到绿牌才进"}
    ]
  }]
}
JSON

R=/tmp/classroom-demo
./collab classroom init --root "$R"
./collab classroom manifest-issue --root "$R" --spec /tmp/manifest.json
./collab classroom screen-add --root "$R" --screen-id SCR-1 --name 普通屏
./collab classroom visitor-add --root "$R" --visit-id VIS-1 --class C1 \
  --deadline "$(date -u -d '+2 hours' +%Y-%m-%dT%H:%M:%S+00:00)"
# 从现有字幕交接包另设窗口时可用 --source-packet 指回 collab 的公开包
./collab classroom handoff-add --root "$R" --screen SCR-1 --manifest PM-DEMO \
  --handoff-id HO-1 \
  --segment 'SEG-LIGHT@1=灯亮请等' --segment 'SEG-GREEN@2=到绿牌才进'
./collab classroom signoff-add --root "$R" --handoff HO-1
./collab classroom audit --root "$R" --screen SCR-1 --markdown /tmp/audit.md

./collab classroom session-start --root "$R" --screen SCR-1 --visit VIS-1 --session SES-1
./collab classroom segment-open  --root "$R" --session SES-1 --segment SEG-LIGHT
./collab classroom segment-read  --root "$R" --session SES-1 --segment SEG-LIGHT
./collab classroom segment-read  --root "$R" --session SES-1 --segment SEG-GREEN
./collab classroom session-complete --root "$R" --session SES-1   # -> CR-xxxx
./collab classroom issue --root "$R" --session SES-1             # -> PASS-xxxx
```

委员三种工况可直接用 `bash examples/classroom_scenario.sh` 复现，或启动 `classroom serve` 后在浏览器里操作；核验时只提交当前界面 `session-complete` 产出的那份 `CR-*` 凭据（界面上的「申请通行回执」按钮也是用当前会话凭据提交）。

普通字幕的原发布流程（`init/deliver/edit/push/merge/ack/audit` 与 `examples/scenario.sh`）保持不变且继续可查；教室支线只是从同一交接入口旁路出来的新窗口，不读取、不依赖馆内 `private/` 旁注。
