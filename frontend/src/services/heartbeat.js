// Heartbeat service: wakes the backend on Render's free tier, keeps it alive, and
// tells the UI whether it is ready to take an upload
import axios from 'axios';

// A cold start takes 40s or more, so one ping has to be allowed to wait that long
export const PING_TIMEOUT_MS = 60 * 1000;
export const RETRY_DELAY_MS = 3 * 1000;
// After failing for this long, stop blocking the UI on the backend
export const MAX_WAKE_MS = 90 * 1000;

class HeartbeatService {
  constructor(apiUrl = null) {
    this.apiUrl = apiUrl;
    this.intervalId = null;
    this.retryId = null;
    this.isRunning = false;
    this.heartbeatInterval = 4 * 60 * 1000; // 4 minutes in milliseconds
    // 'idle' (not started) | 'waking' (no answer yet) | 'ready' | 'unreachable'
    this.status = 'idle';
    this.wakingSince = null;
    this.listeners = new Set();
  }

  // Method to set or update the API URL
  setApiUrl(apiUrl) {
    this.apiUrl = apiUrl;
  }

  // Arrow functions so they can be passed straight to useSyncExternalStore
  subscribe = (listener) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getSnapshot = () => this.status;

  setStatus(status) {
    if (status === this.status) return;
    this.status = status;
    this.listeners.forEach((listener) => listener());
  }

  async sendHeartbeat() {
    if (!this.apiUrl) return false;

    try {
      const response = await axios.get(`${this.apiUrl}/heartbeat`, {
        timeout: PING_TIMEOUT_MS,
        headers: {
          'Accept': 'application/json',
        }
      });
      return response.status === 200;
    } catch {
      return false;
    }
  }

  // Ping, then retry every few seconds until the backend answers or MAX_WAKE_MS passes
  async ping() {
    const ok = await this.sendHeartbeat();
    if (!this.isRunning) return;

    if (ok) {
      this.wakingSince = null;
      this.setStatus('ready');
      return;
    }

    this.wakingSince ??= Date.now();
    if (Date.now() - this.wakingSince >= MAX_WAKE_MS) {
      this.setStatus('unreachable');
      return;
    }
    this.setStatus('waking');
    clearTimeout(this.retryId);
    this.retryId = setTimeout(() => this.ping(), RETRY_DELAY_MS);
  }

  start() {
    if (this.isRunning) return;
    this.isRunning = true;
    this.wakingSince = Date.now();
    this.setStatus('waking');

    this.ping();
    this.intervalId = setInterval(() => this.ping(), this.heartbeatInterval);
  }

  stop() {
    if (!this.isRunning) return;
    this.isRunning = false;
    clearInterval(this.intervalId);
    clearTimeout(this.retryId);
    this.intervalId = null;
    this.retryId = null;
    this.setStatus('idle');
  }

  getStatus() {
    return {
      isRunning: this.isRunning,
      intervalMinutes: this.heartbeatInterval / 60000,
      nextHeartbeat: this.intervalId ? new Date(Date.now() + this.heartbeatInterval) : null
    };
  }
}

// Create a singleton instance
const heartbeatService = new HeartbeatService();

export default heartbeatService;
