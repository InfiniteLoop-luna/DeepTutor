/**
 * Default DeepTutor Server configuration pointing to the host machine
 * (lijing-20251104), with smart multi-address fallback across LAN and Tailscale.
 */

export const DEFAULT_FRONTEND_PORT = 3782;

export const DEFAULT_SERVER_PRESETS = Object.freeze([
  {
    id: 'lan-primary',
    url: 'http://192.168.1.36:3782',
    label: {
      zh: '局域网主地址 (192.168.1.36)',
      en: 'LAN Primary (192.168.1.36)',
    },
  },
  {
    id: 'lan-secondary',
    url: 'http://192.168.1.88:3782',
    label: {
      zh: '局域网备用地址 (192.168.1.88)',
      en: 'LAN Secondary (192.168.1.88)',
    },
  },
  {
    id: 'tailscale',
    url: 'http://100.97.172.57:3782',
    label: {
      zh: 'Tailscale 远程组网 (100.97.172.57)',
      en: 'Tailscale Remote (100.97.172.57)',
    },
  },
  {
    id: 'localhost',
    url: 'http://127.0.0.1:3782',
    label: {
      zh: '本机服务 (127.0.0.1)',
      en: 'This Machine (127.0.0.1)',
    },
  },
]);

export const DEFAULT_FALLBACK_URLS = Object.freeze(
  DEFAULT_SERVER_PRESETS.map(preset => preset.url),
);

