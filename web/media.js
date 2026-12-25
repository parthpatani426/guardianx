/**
 * WebRTC live-session client.
 *
 * Media is peer-to-peer: the server only relays SDP/ICE for a session that the
 * device has already approved. Nothing is recorded or uploaded to the backend.
 *
 * Roles:
 *   sharer  - the Companion. Opens the camera / screen / microphone after an
 *             explicit user action and the browser's own capture prompt.
 *   viewer  - the parent. Receives the stream and renders it.
 */
const TYPE_VIDEO = {
  screen: { video: { frameRate: 15 }, audio: false },
  screen_mic: { video: { frameRate: 15 }, audio: true },
  camera_front: { video: { facingMode: "user" }, audio: false },
  camera_rear: { video: { facingMode: "environment" }, audio: false },
  camera_front_mic: { video: { facingMode: "user" }, audio: true },
  camera_rear_mic: { video: { facingMode: "environment" }, audio: true },
  microphone: { video: false, audio: true },
};

/** True when this session carries sound from the phone. */
export function hasAudio(type) {
  const constraints = TYPE_VIDEO[type];
  return Boolean(constraints && constraints.audio);
}

export class MediaSession {
  constructor({ sessionId, role, token, type, onState, onStream, onError }) {
    this.sessionId = sessionId;
    this.role = role;
    this.token = token;
    this.type = type;
    this.onState = onState || (() => {});
    this.onStream = onStream || (() => {});
    this.onError = onError || (() => {});
    this.pc = null;
    this.socket = null;
    this.stream = null;
    this.remoteStream = null;
    this.iceServers = [];
    this._pendingIce = [];
    this._active = false;
    this._closed = false;
  }

  get active() {
    return this._active;
  }

  async start() {
    this._active = true;
    this._emit("connecting", "Connecting to the device…");
    try {
      if (this.role === "sharer") {
        this.stream = await acquireStream(this.type);
        this._emit("capturing", "Capturing from this device…");
        for (const track of this.stream.getTracks()) {
          track.addEventListener("ended", () => this.stop("stopped_on_device"));
        }
        this.onStream(this.stream);
      }
      await this._openSocket();
      this._createPeer();
      if (this.role === "sharer") {
        await this._offer();
      } else {
        this._emit("waiting", "Waiting for the device to start sending…");
        // Real-world helper: the phone must tap "Start" itself. Say so instead of
        // showing a silent black frame when it has not happened yet.
        this._waitTimer = setTimeout(() => {
          if (this._active && !this.remoteStream) {
            this._emit(
              "waiting",
              "The child device is connected but has not started the camera. Ask them to tap Start on the Child site."
            );
          }
        }, 20000);
      }
    } catch (error) {
      this.stop("error");
      throw error;
    }
  }

  stop(reason = "closed") {
    if (!this._active) return;
    this._active = false;
    this._send({ kind: "bye", reason });
    this._teardown(reason);
  }

  /* ------------------------------------------------------------- internals */
  _emit(state, label) {
    this.onState({ state, label });
  }

  _send(message) {
    if (this.socket && this.socket.readyState === WebSocket.OPEN) {
      try {
        this.socket.send(JSON.stringify(message));
      } catch {
        /* socket closing */
      }
    }
  }

  _openSocket() {
    const protocol = location.protocol === "https:" ? "wss" : "ws";
    const url = `${protocol}://${location.host}/v1/media-sessions/${this.sessionId}/ws?token=${encodeURIComponent(
      this.token
    )}`;

    return new Promise((resolve, reject) => {
      let settled = false;
      let socket;
      try {
        socket = new WebSocket(url);
      } catch {
        reject(new Error("This browser cannot open a signalling channel"));
        return;
      }
      this.socket = socket;

      socket.addEventListener("message", (event) => {
        let message;
        try {
          message = JSON.parse(event.data);
        } catch {
          return;
        }
        if (message.type === "joined") {
          this.iceServers = message.ice_servers || [];
          settled = true;
          resolve();
          return;
        }
        if (message.type === "peer_joined") {
          this._emit("peer_joined", "Both sides are connected…");
          this._onPeerJoined();
          return;
        }
        if (message.kind) this._onSignal(message);
      });

      socket.addEventListener("close", () => {
        if (!settled) {
          settled = true;
          reject(
            new Error(
              "The live channel was refused — the session may have ended or been revoked"
            )
          );
        }
        this._teardown("ended");
      });

      socket.addEventListener("error", () => {
        if (!settled) {
          settled = true;
          reject(new Error("Could not open the live channel"));
        }
      });
    });
  }

  _createPeer() {
    const pc = new RTCPeerConnection({
      iceServers: this.iceServers,
      iceCandidatePoolSize: 2,
      bundlePolicy: "max-bundle",
    });
    this.pc = pc;

    pc.addEventListener("icecandidate", (event) => {
      if (event.candidate) {
        this._send({ kind: "ice", candidate: event.candidate.toJSON?.() ?? event.candidate });
      }
    });

    pc.addEventListener("connectionstatechange", () => {
      const state = pc.connectionState;
      if (state === "connected") {
        clearTimeout(this._waitTimer);
        this._emit("connected", this.role === "viewer" ? "Live" : "Live on this device");
      } else if (state === "connecting") {
        this._emit("connecting", "Establishing the direct connection…");
      } else if (state === "disconnected") {
        this._emit("disconnected", "Connection interrupted — trying to recover…");
      } else if (state === "failed") {
        this._emit("failed", "Connection failed. A TURN relay is needed on this network.");
        this.onError(new Error("ICE negotiation failed"));
      }
    });

    if (this.role === "sharer") {
      for (const track of this.stream.getTracks()) pc.addTrack(track, this.stream);
    } else {
      pc.addEventListener("track", (event) => {
        const [stream] = event.streams;
        this.remoteStream = stream || new MediaStream([event.track]);
        this.onStream(this.remoteStream);
        this._emit("connected", "Live");
      });
    }
  }

  /**
   * A viewer can join after the sharer already sent its offer, and the server keeps no
   * history of SDP. Re-send (or restart) the offer so a late viewer still gets video.
   */
  _onPeerJoined() {
    if (this.role !== "sharer" || !this.pc) return;
    const renegotiate = async () => {
      try {
        const offer = await this.pc.createOffer({ iceRestart: true });
        await this.pc.setLocalDescription(offer);
        this._send({
          kind: "offer",
          type: this.pc.localDescription.type,
          sdp: this.pc.localDescription.sdp,
        });
      } catch (error) {
        this.onError(error);
      }
    };
    renegotiate();
  }

  async _offer() {
    const offer = await this.pc.createOffer();
    await this.pc.setLocalDescription(offer);
    this._send({
      kind: "offer",
      type: this.pc.localDescription.type,
      sdp: this.pc.localDescription.sdp,
    });
    this._emit("negotiating", "Waiting for the viewer to accept…");
  }

  async _onSignal(message) {
    try {
      if (message.kind === "offer" && this.role === "viewer") {
        await this.pc.setRemoteDescription({ type: "offer", sdp: message.sdp });
        const answer = await this.pc.createAnswer();
        await this.pc.setLocalDescription(answer);
        this._send({
          kind: "answer",
          type: this.pc.localDescription.type,
          sdp: this.pc.localDescription.sdp,
        });
        await this._flushIce();
        this._emit("connecting", "Joining the stream…");
      } else if (message.kind === "answer" && this.role === "sharer") {
        await this.pc.setRemoteDescription({ type: "answer", sdp: message.sdp });
        await this._flushIce();
      } else if (message.kind === "ice" && message.candidate) {
        // Candidates can arrive before the remote description exists; queue them.
        if (!this.pc.remoteDescription) {
          this._pendingIce.push(message.candidate);
        } else {
          await this.pc.addIceCandidate(message.candidate);
        }
      } else if (message.kind === "bye") {
        this._teardown("ended");
      }
    } catch (error) {
      this.onError(error);
    }
  }

  async _flushIce() {
    const queued = this._pendingIce.splice(0, this._pendingIce.length);
    for (const candidate of queued) {
      try {
        await this.pc.addIceCandidate(candidate);
      } catch (error) {
        this.onError(error);
      }
    }
  }

  _teardown(reason) {
    if (this._closed) return;
    this._closed = true;
    this._active = false;
    clearTimeout(this._waitTimer);
    this._waitTimer = null;
    try {
      this.pc?.close();
    } catch {
      /* already closed */
    }
    this.pc = null;
    try {
      this.socket?.close();
    } catch {
      /* already closed */
    }
    this.socket = null;
    if (this.stream) {
      for (const track of this.stream.getTracks()) {
        try {
          track.stop();
        } catch {
          /* ignore */
        }
      }
      this.stream.cleanup?.();
    }
    this.stream = null;
    this._pendingIce = [];
    this.remoteStream = null;
    this._emit("ended", reason === "error" ? "The live session could not start" : "Session ended");
  }
}

export async function acquireStream(type) {
  if (!navigator.mediaDevices) {
    throw new Error("This browser has no media capture support");
  }
  const constraints = TYPE_VIDEO[type] || TYPE_VIDEO.screen;
  if (type === "screen" || type === "screen_mic") {
    if (!navigator.mediaDevices.getDisplayMedia) {
      throw new Error("Screen capture is not available in this browser");
    }
    const screen = await navigator.mediaDevices.getDisplayMedia({
      video: { frameRate: 15 },
      audio: false,
      selfBrowserSurface: "exclude",
    });
    if (type === "screen") return screen;
    // Screen pictures plus the phone's own microphone, in one stream.
    let mic = null;
    try {
      mic = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (error) {
      screen.getTracks().forEach((track) => track.stop());
      throw error;
    }
    const mixed = new MediaStream([
      ...screen.getVideoTracks(),
      ...mic.getAudioTracks(),
    ]);
    mixed.cleanup = () => {
      screen.getTracks().forEach((track) => track.stop());
      mic.getTracks().forEach((track) => track.stop());
    };
    return mixed;
  }
  return navigator.mediaDevices.getUserMedia(constraints);
}

export const MEDIA_LABELS = {
  screen: "Screen",
  screen_mic: "Screen with sound",
  camera_front: "Front camera",
  camera_rear: "Back camera",
  camera_front_mic: "Front camera with sound",
  camera_rear_mic: "Back camera with sound",
  microphone: "Microphone",
};
