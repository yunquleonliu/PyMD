## 2026-11-14 Saturday

.venv/bin/python -m pymd_editor.server.serve --dir data --host 0.0.0.0 --port 8080 --no-browser --accounts --trusted-proxies 127.0.0.1,10.0.0.206 &

 ssh -vvv -i /datapai/quickrt/QuickRL/ssh-key-2026-04-09.key opc@155.248.218.120    

 today's job brief

 ## FileSpan — session brief

FileSpan is a local-first workspace for managing and sharing files across devices. Prioritize a simple file experience, with limited preview and manipulation tools; avoid adding an AI assistant.

### Current status
- Photos and videos can be uploaded, listed, and downloaded. Media preview is not implemented.
- The iPhone picker worked in a private Safari tab; the normal tab may have stale cached assets.
- Experimental WebRTC upload works in local tests, but separate-network P2P remains unverified. The current live server has direct upload disabled.
- Oracle Cloud is unstable and is being handled manually. Its intended role is lightweight STUN/signaling—not a target for file-transfer traffic.

### Priorities
1. Stabilize Oracle or evaluate an alternative.
2. Polish the frontend around core file workflows.
3. Improve backend file management.
4. Later, integrate QuickRT for a P2P network and cloud storage.

Preserve local, official-cloud, and self-hosted deployment options. Verify changes with focused tests.

### 2026-11-29

From now on, we are in fine tune mode. I need to ask a few clear questions and probably change code manually. 

Now, let use check a few questions 
1. sometimes the connection fails from another LAN and/or mobile network, why ? show me where is the code and potential problem. 
2. why many pics shows picture processing failed. (BTW, the failed processing pics should be process automaticly ) 
3. Where is the frontend and menu design, show and explain them. I will fine tune them

Ollama to check running and loaded models 
```
ollama list 
ollama ps
```

/datapai/PyMD/.venv/bin/python -m pymd_editor.server.serve --dir data --host 0.0.0.0 --port 8080 --no-browser --accounts --trusted-proxies 127.0.0.1,10.0.0.206  
  
with AI assitant 
FILESPAN_PICTURE_MODEL=qwen2.5vl:7b FILESPAN_PICTURE_GPU_LAYERS=99 \
/datapai/PyMD/.venv/bin/python -m pymd_editor.server.serve --dir data --host 0.0.0.0 --port 8080 --no-browser --accounts --trusted-proxies 127.0.0.1,10.0.0.206

When FileSpan is saved to your Home Screen, it runs in standalone app mode without a browser address bar or reload button:

iPhone / iPad (iOS): Force-close the FileSpan app (swipe up from the bottom and swipe the app card away), then tap the Home Screen icon again. Because sw.js now loads index.html network-first, reopening it fetches the latest version automatically.
(If that Home Screen icon was added before v=27, delete the icon and re-add it from Safari once.)
Android (Chrome): Pull down from the top (pull-to-refresh), or force-close from Recents and reopen.
If you'd like later, we can also add a one-tap Reload button inside Settings for Home Screen mode.

