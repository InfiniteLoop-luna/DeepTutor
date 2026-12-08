const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('desktopClient', {
  platform: process.platform,
  getStatus: () => ipcRenderer.invoke('desktop:status'),
  reconnect: () => ipcRenderer.invoke('desktop:reconnect'),
  openConfig: () => ipcRenderer.invoke('desktop:open-config'),
  cancelConfig: () => ipcRenderer.invoke('desktop:cancel-config'),
  testServer: url => ipcRenderer.invoke('desktop:test-server', url),
  saveServerConfig: payload => ipcRenderer.invoke('desktop:save-config', payload),
  onStatus: callback => {
    ipcRenderer.on('desktop:status', (_event, snapshot) => callback(snapshot));
  },
});
