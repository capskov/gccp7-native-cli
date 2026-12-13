# 下载广材助手原厂信息价

| `--source` | 原厂专业 | 查价口径 |
|---|---|---|
| `association` | 京标价协 | 北京信息价（京标价协） |
| `construction` | 房建 | 北京信息价（房建） |
| `highway` | 公路 | 北京市公路工程指导价格；原包未给含税价时不补造 |

缺包：用 `Get-Process GBE64 | Select Id,MainWindowHandle,MainWindowTitle` 找到准确的概算窗口，把它放在主屏幕最大化。示例：

```powershell
gccp price-native-download --source highway --period 2026-08 --window-handle <实际句柄>
gccp price-catalog --source highway --period 2026-08 --text 碎石
```

- 有包：省掉窗口句柄即可校验，`already_local` 不重下。首次下载前进入广联达已打开的概算页即可，不要求停在广材窗口。
- 下载不会载价，不编辑或保存概算。专业、月份或下载页识别不到就停止；超时先查该月缓存，不能假定成功或直接重放。
- 从本地缓存读包时按文件名和发行方校验来源，并解析实际报价。不要把协会官网 PDF、房建包或独立市场价库当成京标价协原厂包，也不相互替代。
- 本机开发验证：Windows 11 x64、GCCP7 7.5000.2.4、中文界面及 Windows 简体中文 OCR。需前台可见页面，操作时不要并行点鼠标。不承诺跨年翻页、远程后台桌面、不同广材版本或显示缩放；相应布局识别不通过会停止。源码使用 `examples/build-native-price-helper.ps1` 编译；标准 Windows 构建会将辅助程序打入 wheel。
