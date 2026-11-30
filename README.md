# FileSpan

FileSpan 是私有跨设备的文件工作区：文件可以保存在自己的设备或服务器上，而不必放在公共云中。

**当前状态：**可以浏览服务端目录、编辑 Markdown、预览 PDF、照片和视频，并使用 PDF 页面工具。自动同步、安全配对、跨设备分享和按需离线文件仍是未来目标，尚未实现。默认单用户接口不提供身份验证，不能直接暴露给不可信网络。

## 本地启动 Web 应用

```bash
python -m venv .venv
# Linux/macOS: source .venv/bin/activate
# Windows:     .venv\Scripts\activate
python -m pip install -e ".[server]"
python -m pymd_editor serve --dir ./data --host 127.0.0.1 --port 8765 --no-browser
```

访问 <http://127.0.0.1:8765>。`--dir` 指定服务端允许浏览和编辑的目录。
`pymd_editor` 和 `pymd` 等内部名称暂时保留，以兼容现有安装和数据。

## 主要功能

- Markdown 编辑、实时预览、WYSIWYG、主题切换和图片插入。
- 浏览器端绑定本地文件夹，或使用稳定的逻辑文件夹浏览和组织服务端文件；
  重命名、移动和移出视图不会修改已上传文件的服务端路径。
- 上传、浏览、预览和下载照片及视频；预览支持情况取决于浏览器的格式和编解码器。
- 可选的受保护 WebRTC 直传测试版可保存原件和工作副本；同盘两份文件不是独立备份。配置和限制见 [DEPLOYMENT.md](DEPLOYMENT.md#protected-direct-upload-test-version)。
- 移动端先显示文件列表，点击文件预览，再通过 **My files** 返回；服务端文件旁的菜单提供重命名和删除。
- 桌面端可拖动文件列表旁的分隔线，或聚焦后使用方向键调整宽度；刷新页面后恢复默认宽度。
- 导出 Word；Qt 桌面版支持导出 PDF。后端还提供 PDF 查看、页面提取、合并、
  插入和转换工具。
- 安装 `desktop` 扩展后启动 Qt 桌面应用：

  ```bash
  python -m pip install -e ".[desktop]"
  python -m pymd_editor
  ```

纯浏览器模式适合演示及本地文件夹编辑，但不提供后端 PDF 转换或服务端文件操作。
浏览、下载和上传文件不等同于自动同步；同步也不是备份。

## 文档

- [README_en.md](README_en.md)：英文项目简介和快速启动
- [DEPLOYMENT.md](DEPLOYMENT.md)：本地、浏览器、云端和自托管部署边界
- [DEVELOPMENT.md](DEVELOPMENT.md)：代码结构、API 能力和验证方式
- [EXAMPLE.md](EXAMPLE.md)：Markdown 编辑示例

## 许可证

MIT，详见 [LICENSE](LICENSE)。
