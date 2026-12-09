# OpenList 写操作压测报告（M0）

- 开始：`2026-12-06T15:46:56.309338+00:00`
- 结束：`2026-12-06T15:49:32.703803+00:00`
- 授权根目录：`/123/Test`, `/BAIDU/Test`, `/QUARK/Test`
- 指令：每个根目录下新建 `_mediaspider_write_test_*` 专用目录，测试后清理

## 总览

| 根目录 | 操作数 | 通过 | 失败 | 上传编码 | 清理 | 结论 |
|---|---:|---:|---:|---|---|---|
| `/123/Test` | 71 | 70 | 1 | all | ✅ | ⚠️ 有问题 |
| `/BAIDU/Test` | 71 | 70 | 1 | all | ✅ | ⚠️ 有问题 |
| `/QUARK/Test` | 74 | 71 | 3 | slashes | ✅ | ⚠️ 有问题 |

## `/123/Test`

- 测试目录：`/123/Test/_mediaspider_write_test_20261206_154656_a9d3`
- 上传编码：`all`
- 清理：成功
- 备注：
  - temp+rename overwrite did not produce the expected content; trying remove+upload

上传模式尝试：

| 文件 | 模式 | 结果 | HTTP | Code | 耗时 ms | 信息 |
|---|---|---|---:|---:|---:|---|
| hello.txt | all | 成功 | 200 | 200 | 1796 | success |
| 中文 文件名.txt | all | 成功 | 200 | 200 | 344 | success |
| episode.nfo | all | 成功 | 200 | 200 | 143 | success |
| small.bin | all | 成功 | 200 | 200 | 162 | success |
| large.txt | all | 成功 | 200 | 200 | 120 | success |
| payload.bin | all | 成功 | 200 | 200 | 124 | success |
| safe.nfo | all | 成功 | 200 | 200 | 133 | success |
| safe.tmp.nfo | all | 成功 | 200 | 200 | 122 | success |
| safe.nfo | all | 成功 | 200 | 200 | 138 | success |

| 操作 | 预期 | 实际 | HTTP | Code | 耗时 ms | 信息 |
|---|---|---|---:|---:|---:|---|
| list root | 成功 | 成功 | 200 | 200 | 180 | success |
| mkdir test dir | 成功 | 成功 | 200 | 200 | 759 | success |
| upload hello.txt | 成功 | 成功 | 200 | 200 | 1796 | success (mode=all) |
| verify upload hello.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| upload 中文 文件名.txt | 成功 | 成功 | 200 | 200 | 344 | success (mode=all) |
| verify upload 中文 文件名.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| upload episode.nfo | 成功 | 成功 | 200 | 200 | 143 | success (mode=all) |
| verify upload episode.nfo | 成功 | 成功 | 200 | 200 | 0 |  |
| upload small.bin (1 KiB) | 成功 | 成功 | 200 | 200 | 162 | success (mode=all) |
| verify upload small.bin | 成功 | 成功 | 200 | 200 | 0 |  |
| upload large.txt (64 KiB) | 成功 | 成功 | 200 | 200 | 120 | success (mode=all) |
| verify upload large.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| upload payload.bin (64 KiB) | 成功 | 成功 | 200 | 200 | 124 | success (mode=all) |
| verify upload payload.bin | 成功 | 成功 | 200 | 200 | 0 |  |
| list test dir | 成功 | 成功 | 200 | 200 | 698 | success |
| verify uploaded names | 成功 | 成功 | 200 | 200 | 0 |  |
| get hello.txt | 成功 | 成功 | 200 | 200 | 1 | success |
| verify hello.txt size | 成功 | 成功 | 200 | 200 | 0 |  |
| download+verify hello.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| get 中文 文件名.txt | 成功 | 成功 | 200 | 200 | 1 | success |
| verify 中文 文件名.txt size | 成功 | 成功 | 200 | 200 | 0 |  |
| download+verify 中文 文件名.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| get small.bin | 成功 | 成功 | 200 | 200 | 2 | success |
| verify small.bin size | 成功 | 成功 | 200 | 200 | 0 |  |
| download+verify small.bin | 成功 | 成功 | 200 | 200 | 0 |  |
| get large.txt | 成功 | 成功 | 200 | 200 | 1 | success |
| verify large.txt size | 成功 | 成功 | 200 | 200 | 0 |  |
| download+verify large.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| get payload.bin | 成功 | 成功 | 200 | 200 | 1 | success |
| verify payload.bin size | 成功 | 成功 | 200 | 200 | 0 |  |
| download+verify payload.bin | 成功 | 成功 | 200 | 200 | 0 |  |
| rename hello.txt -> renamed_1.txt | 成功 | 成功 | 200 | 200 | 78 | success |
| verify rename renamed_1.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| rename renamed_1.txt -> renamed_2.txt | 成功 | 成功 | 200 | 200 | 123 | success |
| verify rename renamed_2.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| rename renamed_2.txt -> renamed_3.txt | 成功 | 成功 | 200 | 200 | 717 | success |
| verify rename renamed_3.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| rename renamed_3.txt -> renamed_4.txt | 成功 | 成功 | 200 | 200 | 704 | success |
| verify rename renamed_4.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| rename renamed_4.txt -> renamed_5.txt | 成功 | 成功 | 200 | 200 | 678 | success |
| verify rename renamed_5.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| rename renamed_5.txt -> hello.txt | 成功 | 成功 | 200 | 200 | 699 | success |
| mkdir sub | 成功 | 成功 | 200 | 200 | 85 | success |
| verify mkdir sub | 成功 | 成功 | 200 | 200 | 0 |  |
| move hello.txt -> sub/ | 成功 | 成功 | 200 | 200 | 764 | success |
| verify move | 成功 | 成功 | 200 | 200 | 0 |  |
| move sub/hello.txt -> back | 成功 | 成功 | 200 | 200 | 100 | success |
| verify move back | 成功 | 成功 | 200 | 200 | 0 |  |
| upload episode.nfo overwrite=false (expected fail) | 失败 | 失败 | 200 | 403 | 1 | file exists (mode=all) |
| upload episode.nfo overwrite=true | 成功 | 成功 | 200 | 200 | 126 | success (mode=all) |
| get episode.nfo (overwritten) | 成功 | 成功 | 200 | 200 | 2 | success |
| verify episode.nfo (overwritten) size | 成功 | 成功 | 200 | 200 | 0 |  |
| download+verify episode.nfo (overwritten) | 成功 | 成功 | 200 | 200 | 0 |  |
| upload safe.nfo (A) | 成功 | 成功 | 200 | 200 | 133 | success (mode=all) |
| verify upload safe.nfo | 成功 | 成功 | 200 | 200 | 0 |  |
| upload safe.tmp.nfo (B) | 成功 | 成功 | 200 | 200 | 122 | success (mode=all) |
| verify upload safe.tmp.nfo | 成功 | 成功 | 200 | 200 | 0 |  |
| rename safe.tmp.nfo -> safe.nfo (overwrite) | 成功 | 失败 | 200 | 500 | 55 | 当前目录有重名文件 |
| remove safe.nfo | 成功 | 成功 | 200 | 200 | 60 | success |
| re-upload safe.nfo (B) | 成功 | 成功 | 200 | 200 | 138 | success (mode=all) |
| verify upload safe.nfo | 成功 | 成功 | 200 | 200 | 0 |  |
| get safe.nfo via remove+upload | 成功 | 成功 | 200 | 200 | 1 | success |
| verify safe.nfo via remove+upload size | 成功 | 成功 | 200 | 200 | 0 |  |
| download+verify safe.nfo via remove+upload | 成功 | 成功 | 200 | 200 | 0 |  |
| rename missing file (expected fail) | 失败 | 失败 | 200 | 500 | 2 | failed to get src object: object not found |
| cleanup list /123/Test/_mediaspider_write_test_20261206_154656_a9d3 | 成功 | 成功 | 200 | 200 | 493 | success |
| cleanup files in /123/Test/_mediaspider_write_test_20261206_154656_a9d3 | 成功 | 成功 | 200 | 200 | 479 | success |
| cleanup list /123/Test/_mediaspider_write_test_20261206_154656_a9d3/sub | 成功 | 成功 | 200 | 200 | 209 | success |
| cleanup dir /123/Test/_mediaspider_write_test_20261206_154656_a9d3/sub | 成功 | 成功 | 200 | 200 | 62 | success |
| remove test dir | 成功 | 成功 | 200 | 200 | 100 | success |
| verify test dir removed | 成功 | 成功 | 200 | 200 | 0 |  |

## `/BAIDU/Test`

- 测试目录：`/BAIDU/Test/_mediaspider_write_test_20261206_154715_6e9d`
- 上传编码：`all`
- 清理：成功
- 备注：
  - temp+rename overwrite did not produce the expected content; trying remove+upload

上传模式尝试：

| 文件 | 模式 | 结果 | HTTP | Code | 耗时 ms | 信息 |
|---|---|---|---:|---:|---:|---|
| hello.txt | all | 成功 | 200 | 200 | 3819 | success |
| 中文 文件名.txt | all | 成功 | 200 | 200 | 1726 | success |
| episode.nfo | all | 成功 | 200 | 200 | 984 | success |
| small.bin | all | 成功 | 200 | 200 | 1099 | success |
| large.txt | all | 成功 | 200 | 200 | 2693 | success |
| payload.bin | all | 成功 | 200 | 200 | 1759 | success |
| safe.nfo | all | 成功 | 200 | 200 | 1362 | success |
| safe.tmp.nfo | all | 成功 | 200 | 200 | 984 | success |
| safe.nfo | all | 成功 | 200 | 200 | 950 | success |

| 操作 | 预期 | 实际 | HTTP | Code | 耗时 ms | 信息 |
|---|---|---|---:|---:|---:|---|
| list root | 成功 | 成功 | 200 | 200 | 468 | success |
| mkdir test dir | 成功 | 成功 | 200 | 200 | 459 | success |
| upload hello.txt | 成功 | 成功 | 200 | 200 | 3819 | success (mode=all) |
| verify upload hello.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| upload 中文 文件名.txt | 成功 | 成功 | 200 | 200 | 1726 | success (mode=all) |
| verify upload 中文 文件名.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| upload episode.nfo | 成功 | 成功 | 200 | 200 | 984 | success (mode=all) |
| verify upload episode.nfo | 成功 | 成功 | 200 | 200 | 0 |  |
| upload small.bin (1 KiB) | 成功 | 成功 | 200 | 200 | 1099 | success (mode=all) |
| verify upload small.bin | 成功 | 成功 | 200 | 200 | 0 |  |
| upload large.txt (64 KiB) | 成功 | 成功 | 200 | 200 | 2693 | success (mode=all) |
| verify upload large.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| upload payload.bin (64 KiB) | 成功 | 成功 | 200 | 200 | 1759 | success (mode=all) |
| verify upload payload.bin | 成功 | 成功 | 200 | 200 | 0 |  |
| list test dir | 成功 | 成功 | 200 | 200 | 367 | success |
| verify uploaded names | 成功 | 成功 | 200 | 200 | 0 |  |
| get hello.txt | 成功 | 成功 | 200 | 200 | 1 | success |
| verify hello.txt size | 成功 | 成功 | 200 | 200 | 0 |  |
| download+verify hello.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| get 中文 文件名.txt | 成功 | 成功 | 200 | 200 | 1 | success |
| verify 中文 文件名.txt size | 成功 | 成功 | 200 | 200 | 0 |  |
| download+verify 中文 文件名.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| get small.bin | 成功 | 成功 | 200 | 200 | 1 | success |
| verify small.bin size | 成功 | 成功 | 200 | 200 | 0 |  |
| download+verify small.bin | 成功 | 成功 | 200 | 200 | 0 |  |
| get large.txt | 成功 | 成功 | 200 | 200 | 1 | success |
| verify large.txt size | 成功 | 成功 | 200 | 200 | 0 |  |
| download+verify large.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| get payload.bin | 成功 | 成功 | 200 | 200 | 2 | success |
| verify payload.bin size | 成功 | 成功 | 200 | 200 | 0 |  |
| download+verify payload.bin | 成功 | 成功 | 200 | 200 | 0 |  |
| rename hello.txt -> renamed_1.txt | 成功 | 成功 | 200 | 200 | 460 | success |
| verify rename renamed_1.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| rename renamed_1.txt -> renamed_2.txt | 成功 | 成功 | 200 | 200 | 633 | success |
| verify rename renamed_2.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| rename renamed_2.txt -> renamed_3.txt | 成功 | 成功 | 200 | 200 | 450 | success |
| verify rename renamed_3.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| rename renamed_3.txt -> renamed_4.txt | 成功 | 成功 | 200 | 200 | 1265 | success |
| verify rename renamed_4.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| rename renamed_4.txt -> renamed_5.txt | 成功 | 成功 | 200 | 200 | 497 | success |
| verify rename renamed_5.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| rename renamed_5.txt -> hello.txt | 成功 | 成功 | 200 | 200 | 434 | success |
| mkdir sub | 成功 | 成功 | 200 | 200 | 898 | success |
| verify mkdir sub | 成功 | 成功 | 200 | 200 | 0 |  |
| move hello.txt -> sub/ | 成功 | 成功 | 200 | 200 | 721 | success |
| verify move | 成功 | 成功 | 200 | 200 | 0 |  |
| move sub/hello.txt -> back | 成功 | 成功 | 200 | 200 | 502 | success |
| verify move back | 成功 | 成功 | 200 | 200 | 0 |  |
| upload episode.nfo overwrite=false (expected fail) | 失败 | 失败 | 200 | 403 | 1 | file exists (mode=all) |
| upload episode.nfo overwrite=true | 成功 | 成功 | 200 | 200 | 1421 | success (mode=all) |
| get episode.nfo (overwritten) | 成功 | 成功 | 200 | 200 | 1 | success |
| verify episode.nfo (overwritten) size | 成功 | 成功 | 200 | 200 | 0 |  |
| download+verify episode.nfo (overwritten) | 成功 | 成功 | 200 | 200 | 0 |  |
| upload safe.nfo (A) | 成功 | 成功 | 200 | 200 | 1362 | success (mode=all) |
| verify upload safe.nfo | 成功 | 成功 | 200 | 200 | 0 |  |
| upload safe.tmp.nfo (B) | 成功 | 成功 | 200 | 200 | 984 | success (mode=all) |
| verify upload safe.tmp.nfo | 成功 | 成功 | 200 | 200 | 0 |  |
| rename safe.tmp.nfo -> safe.nfo (overwrite) | 成功 | 失败 | 200 | 500 | 4862 | req: [https://pan.baidu.com/rest/2.0/xpan/file] ,errno: 12, refer to https://pan.baidu.com/union/doc/ |
| remove safe.nfo | 成功 | 成功 | 200 | 200 | 675 | success |
| re-upload safe.nfo (B) | 成功 | 成功 | 200 | 200 | 950 | success (mode=all) |
| verify upload safe.nfo | 成功 | 成功 | 200 | 200 | 0 |  |
| get safe.nfo via remove+upload | 成功 | 成功 | 200 | 200 | 1 | success |
| verify safe.nfo via remove+upload size | 成功 | 成功 | 200 | 200 | 0 |  |
| download+verify safe.nfo via remove+upload | 成功 | 成功 | 200 | 200 | 0 |  |
| rename missing file (expected fail) | 失败 | 失败 | 200 | 500 | 1 | failed to get src object: object not found |
| cleanup list /BAIDU/Test/_mediaspider_write_test_20261206_154715_6e9d | 成功 | 成功 | 200 | 200 | 247 | success |
| cleanup files in /BAIDU/Test/_mediaspider_write_test_20261206_154715_6e9d | 成功 | 成功 | 200 | 200 | 9588 | success |
| cleanup list /BAIDU/Test/_mediaspider_write_test_20261206_154715_6e9d/sub | 成功 | 成功 | 200 | 200 | 193 | success |
| cleanup dir /BAIDU/Test/_mediaspider_write_test_20261206_154715_6e9d/sub | 成功 | 成功 | 200 | 200 | 720 | success |
| remove test dir | 成功 | 成功 | 200 | 200 | 742 | success |
| verify test dir removed | 成功 | 成功 | 200 | 200 | 0 |  |

## `/QUARK/Test`

- 测试目录：`/QUARK/Test/_mediaspider_write_test_20261206_154806_ef73`
- 上传编码：`slashes`
- 清理：成功
- 备注：
  - overwrite upload returned success but file was not visible; retrying once
  - temp+rename overwrite did not produce the expected content; trying remove+upload

上传模式尝试：

| 文件 | 模式 | 结果 | HTTP | Code | 耗时 ms | 信息 |
|---|---|---|---:|---:|---:|---|
| hello.txt | all | 失败 | 200 | 500 | 371 | failed to get dir [/Test/_mediaspider_write_test_20261206_154806_ef73]: object not found |
| hello.txt | slashes | 成功 | 200 | 200 | 1111 | success |
| 中文 文件名.txt | all | 成功 | 200 | 200 | 763 | success |
| episode.nfo | all | 成功 | 200 | 200 | 803 | success |
| small.bin | all | 成功 | 200 | 200 | 574 | success |
| large.txt | all | 成功 | 200 | 200 | 711 | success |
| payload.bin | all | 成功 | 200 | 200 | 870 | success |
| safe.nfo | all | 成功 | 200 | 200 | 590 | success |
| safe.tmp.nfo | all | 成功 | 200 | 200 | 548 | success |
| safe.nfo | all | 失败 | 200 | 500 | 230 | 网盘请求异常，错误信息：43010 upload proof fail:[{0}] |
| safe.nfo | slashes | 失败 | 200 | 500 | 148 | 网盘请求异常，错误信息：43010 upload proof fail:[{0}] |
| safe.nfo | raw | 成功 | 200 | 200 | 244 | success |

| 操作 | 预期 | 实际 | HTTP | Code | 耗时 ms | 信息 |
|---|---|---|---:|---:|---:|---|
| list root | 成功 | 成功 | 200 | 200 | 292 | success |
| mkdir test dir | 成功 | 成功 | 200 | 200 | 231 | success |
| upload hello.txt | 成功 | 成功 | 200 | 200 | 1111 | success (mode=slashes) |
| verify upload hello.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| upload 中文 文件名.txt | 成功 | 成功 | 200 | 200 | 763 | success (mode=all) |
| verify upload 中文 文件名.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| upload episode.nfo | 成功 | 成功 | 200 | 200 | 803 | success (mode=all) |
| verify upload episode.nfo | 成功 | 成功 | 200 | 200 | 0 |  |
| upload small.bin (1 KiB) | 成功 | 成功 | 200 | 200 | 574 | success (mode=all) |
| verify upload small.bin | 成功 | 成功 | 200 | 200 | 0 |  |
| upload large.txt (64 KiB) | 成功 | 成功 | 200 | 200 | 711 | success (mode=all) |
| verify upload large.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| upload payload.bin (64 KiB) | 成功 | 成功 | 200 | 200 | 870 | success (mode=all) |
| verify upload payload.bin | 成功 | 成功 | 200 | 200 | 0 |  |
| list test dir | 成功 | 成功 | 200 | 200 | 135 | success |
| verify uploaded names | 成功 | 成功 | 200 | 200 | 0 |  |
| get hello.txt | 成功 | 成功 | 200 | 200 | 1 | success |
| verify hello.txt size | 成功 | 成功 | 200 | 200 | 0 |  |
| download+verify hello.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| get 中文 文件名.txt | 成功 | 成功 | 200 | 200 | 1 | success |
| verify 中文 文件名.txt size | 成功 | 成功 | 200 | 200 | 0 |  |
| download+verify 中文 文件名.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| get small.bin | 成功 | 成功 | 200 | 200 | 1 | success |
| verify small.bin size | 成功 | 成功 | 200 | 200 | 0 |  |
| download+verify small.bin | 成功 | 成功 | 200 | 200 | 0 |  |
| get large.txt | 成功 | 成功 | 200 | 200 | 2 | success |
| verify large.txt size | 成功 | 成功 | 200 | 200 | 0 |  |
| download+verify large.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| get payload.bin | 成功 | 成功 | 200 | 200 | 1 | success |
| verify payload.bin size | 成功 | 成功 | 200 | 200 | 0 |  |
| download+verify payload.bin | 成功 | 成功 | 200 | 200 | 0 |  |
| rename hello.txt -> renamed_1.txt | 成功 | 成功 | 200 | 200 | 95 | success |
| verify rename renamed_1.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| rename renamed_1.txt -> renamed_2.txt | 成功 | 成功 | 200 | 200 | 196 | success |
| verify rename renamed_2.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| rename renamed_2.txt -> renamed_3.txt | 成功 | 成功 | 200 | 200 | 194 | success |
| verify rename renamed_3.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| rename renamed_3.txt -> renamed_4.txt | 成功 | 成功 | 200 | 200 | 219 | success |
| verify rename renamed_4.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| rename renamed_4.txt -> renamed_5.txt | 成功 | 成功 | 200 | 200 | 190 | success |
| verify rename renamed_5.txt | 成功 | 成功 | 200 | 200 | 0 |  |
| rename renamed_5.txt -> hello.txt | 成功 | 成功 | 200 | 200 | 169 | success |
| mkdir sub | 成功 | 成功 | 200 | 200 | 168 | success |
| verify mkdir sub | 成功 | 成功 | 200 | 200 | 0 |  |
| move hello.txt -> sub/ | 成功 | 成功 | 200 | 200 | 257 | success |
| verify move | 成功 | 成功 | 200 | 200 | 0 |  |
| move sub/hello.txt -> back | 成功 | 成功 | 200 | 200 | 158 | success |
| verify move back | 成功 | 成功 | 200 | 200 | 0 |  |
| upload episode.nfo overwrite=false (expected fail) | 失败 | 失败 | 200 | 403 | 1 | file exists (mode=slashes) |
| upload episode.nfo overwrite=true | 成功 | 成功 | 200 | 200 | 1170 | success (mode=slashes) |
| retry upload episode.nfo overwrite=true | 成功 | 成功 | 200 | 200 | 263 | success (mode=slashes) |
| get episode.nfo (overwritten) | 成功 | 成功 | 200 | 200 | 1 | success |
| verify episode.nfo (overwritten) size | 成功 | 成功 | 200 | 200 | 0 |  |
| download+verify episode.nfo (overwritten) | 成功 | 成功 | 200 | 200 | 0 |  |
| upload safe.nfo (A) | 成功 | 成功 | 200 | 200 | 590 | success (mode=all) |
| verify upload safe.nfo | 成功 | 成功 | 200 | 200 | 0 |  |
| upload safe.tmp.nfo (B) | 成功 | 成功 | 200 | 200 | 548 | success (mode=all) |
| verify upload safe.tmp.nfo | 成功 | 成功 | 200 | 200 | 0 |  |
| rename safe.tmp.nfo -> safe.nfo (overwrite) | 成功 | 失败 | 200 | 500 | 129 | 网盘请求异常，错误信息：23008 file is doloading[存在同名文件] |
| rename safe.tmp.nfo -> safe.nfo (overwrite) (retry 2) | 成功 | 失败 | 200 | 500 | 99 | 网盘请求异常，错误信息：23008 file is doloading[存在同名文件] |
| rename safe.tmp.nfo -> safe.nfo (overwrite) (retry 3) | 成功 | 失败 | 200 | 500 | 134 | 网盘请求异常，错误信息：23008 file is doloading[存在同名文件] |
| remove safe.nfo | 成功 | 成功 | 200 | 200 | 188 | success |
| re-upload safe.nfo (B) | 成功 | 成功 | 200 | 200 | 244 | success (mode=raw) |
| verify upload safe.nfo | 成功 | 成功 | 200 | 200 | 0 |  |
| get safe.nfo via remove+upload | 成功 | 成功 | 200 | 200 | 1 | success |
| verify safe.nfo via remove+upload size | 成功 | 成功 | 200 | 200 | 0 |  |
| download+verify safe.nfo via remove+upload | 成功 | 成功 | 200 | 200 | 0 |  |
| rename missing file (expected fail) | 失败 | 失败 | 200 | 500 | 2 | failed to get src object: object not found |
| cleanup list /QUARK/Test/_mediaspider_write_test_20261206_154806_ef73 | 成功 | 成功 | 200 | 200 | 91 | success |
| cleanup files in /QUARK/Test/_mediaspider_write_test_20261206_154806_ef73 | 成功 | 成功 | 200 | 200 | 2454 | success |
| cleanup list /QUARK/Test/_mediaspider_write_test_20261206_154806_ef73/sub | 成功 | 成功 | 200 | 200 | 76 | success |
| cleanup dir /QUARK/Test/_mediaspider_write_test_20261206_154806_ef73/sub | 成功 | 成功 | 200 | 200 | 171 | success |
| remove test dir | 成功 | 成功 | 200 | 200 | 158 | success |
| verify test dir removed | 成功 | 成功 | 200 | 200 | 0 |  |

## 对实现的含义

- 写操作必须逐项检查 `code == 200`；HTTP 200 不等于业务成功。
- 上传路径使用 `File-Path` 头，报告中的「上传编码」记录了哪种编码在该驱动上生效。
- `Overwrite=false` 的行为按驱动而异；实现必须在覆盖前自行备份，不能只依赖服务端拒绝。
- 直接覆盖（`Overwrite=true`）在 QUARK 上可能返回 200 但文件不可见，甚至重试报 `43010 upload proof fail`；优先使用「上传临时文件 → rename 覆盖」或「备份 → 删除 → 上传」。
- 上传 / mkdir / move 之后都要轮询验证，QUARK 存在明显的最终一致性窗口。
- 清理失败时，报告会给出残留测试目录路径；测试目录名始终以 `_mediaspider_write_test_` 开头。
