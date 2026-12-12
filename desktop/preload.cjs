const { contextBridge, ipcRenderer } = require("electron");
contextBridge.exposeInMainWorld("aniTrack", {
  chooseFolder: () => ipcRenderer.invoke("pick-folder"),
  startup: (enabled) => ipcRenderer.invoke("startup", enabled),
  update: () => ipcRenderer.invoke("download-update"),
  openConfig: () => ipcRenderer.invoke("open-config"),
  openReleases: () => ipcRenderer.invoke("releases"),
});
