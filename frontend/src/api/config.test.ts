import { describe, expect, it } from 'vitest';
import { backendUrl, wsUrl } from './config';

describe('where the dashboard looks for the API', () => {
  it('is the address the page came from, in a normal build', () => {
    expect(backendUrl(undefined, false, 'https://pulseai.example.org')).toBe('https://pulseai.example.org');
    expect(backendUrl('', false, 'http://localhost:8080')).toBe('http://localhost:8080');
    expect(backendUrl('  ', false, 'http://192.168.1.20:8080')).toBe('http://192.168.1.20:8080');
  });

  it('is the configured address when the build names one', () => {
    expect(backendUrl('http://127.0.0.1:8123/', false, 'http://127.0.0.1:8080')).toBe('http://127.0.0.1:8123');
  });

  it('is port 8000 under `npm run dev`', () => {
    expect(backendUrl(undefined, true, 'http://localhost:5173')).toBe('http://localhost:8000');
  });

  it('uses an encrypted WebSocket exactly when the API is on https', () => {
    expect(wsUrl('https://pulseai.example.org')).toBe('wss://pulseai.example.org/ws');
    expect(wsUrl('http://localhost:8080')).toBe('ws://localhost:8080/ws');
  });
});
