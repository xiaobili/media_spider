# QUARK 文件类型 / 大小聚焦探测

- 目标：区分 QUARK 上传消失是「扩展名过滤」「二进制内容」「大小限制」还是「最终一致性」
- 路径：`/QUARK/Test/_mediaspider_write_test_file_probe_<timestamp>`（测试后已删除）
- 方法：同一批文件上传后等待 **30 秒**，再用 `get` + `list` 双重检查

## 测试文件

| 文件 | 大小 | 内容 |
|---|---:|---|
| `poster.jpg` | 166,339 B | Pillow 生成的 512×512 JPEG |
| `poster.bin` | 166,339 B | 同一份 JPEG 字节，`.bin` 扩展名 |
| `poster.txt` | 166,339 B | 同一份 JPEG 字节，`.txt` 扩展名 |
| `payload.bin` | 65,536 B | `x` 重复 64 KiB |
| `payload.jpg` | 65,536 B | `x` 重复 64 KiB |
| `payload.txt` | 65,536 B | `x` 重复 64 KiB |

## 结果

- 6 个文件上传均返回 `code=200`
- 等待 30 秒后：**6/6 全部出现在 `list` 中，`get` 全部成功，size 与上传字节数一致**
- 测试目录清理成功

| 文件 | 上传 | list 可见 | get | size |
|---|---|---|---|---|
| poster.jpg | ✅ | ✅ | ✅ | 166339 |
| poster.bin | ✅ | ✅ | ✅ | 166339 |
| poster.txt | ✅ | ✅ | ✅ | 166339 |
| payload.bin | ✅ | ✅ | ✅ | 65536 |
| payload.jpg | ✅ | ✅ | ✅ | 65536 |
| payload.txt | ✅ | ✅ | ✅ | 65536 |

## 结论

1. **QUARK 不按扩展名过滤**：`.bin`、`.txt`、`.jpg` 都能稳定保存。
2. **QUARK 不按二进制内容或 64 KiB 大小过滤**：64 KiB 二进制与 64 KiB 文本表现一致。
3. **先前 `payload.bin` 消失是最终一致性窗口**：上传返回 200、`get` 可见，但 `list` 可能短暂缺失；30 秒后一致。
4. **实现要求**：
   - 上传后同时轮询 `get` 与 `list`，两者一致才算成功；QUARK 建议超时 **45 秒**。
   - 不要因为一次 `list` 缺失就立即重传；先等待并复核，避免重复上传。
   - 海报（约 100–500 KB 的 JPEG）在 QUARK 上不受影响。

> 主写压测报告：[openlist-write-report.md](openlist-write-report.md)
