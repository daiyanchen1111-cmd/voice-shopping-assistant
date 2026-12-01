// Hero component (st.components.v2): the 3D winged microphone, voice / text / upload input,
// the top picks and playback of the spoken answer. Python side: src/shopagent/app/hero.py.
//
// Contract with Python
//   data      HeroData (handled, turn_id, picks, status, status_label, hint, disabled,
//             speak, audio, error); status is live | catalog | offline, error is {title, body},
//             hint is the line under the status pill or null
//   triggers  ask   {text}               a typed request
//             audio {b64, mime, source}  a recording (16 kHz mono WAV) or an uploaded file
//   state     speak bool                 spoken answers on / off
//
// Every string that comes from Python is written with textContent: agent, user and web
// text never becomes markup. Icons are the page's --sa-i-<name> variables (styles.APP_CSS),
// which inherit into the shadow root; Python never chooses one.

const THREE_URL = '/app/static/vendor/three.module.min.js';
const ROOM_URL = '/app/static/vendor/RoomEnvironment.js';
const ROUNDED_URL = '/app/static/vendor/RoundedBoxGeometry.js';
const FALLBACK_URL = '/app/static/hero/mic-fallback.png';
const REDUCED = window.matchMedia('(prefers-reduced-motion: reduce)');
const MAX_RECORD_MS = 15000;
const MIN_RECORDING_BYTES = 1500;
const MAX_UPLOAD_BYTES = 25 * 1024 * 1024;
const ASR_RATE = 16000;
const UPLOAD_MIME = { wav: 'audio/wav', mp3: 'audio/mpeg', m4a: 'audio/mp4' };
const TALK = {
  idle: 'Tap the mic to talk',
  listening: 'Listening, tap to stop',
  thinking: 'Searching the catalog',
  speaking: 'Speaking',
  offline: 'The assistant is offline',
};
const ICON = {
  speakerOn: 'var(--sa-i-speaker-on)',
  speakerOff: 'var(--sa-i-speaker-off)',
  noAnswer: 'var(--sa-i-no-answer)',  // every notice that comes from Python
};
const MSG = {
  micBlocked: { title: 'Microphone blocked', body: 'Allow it in the browser, or type instead.', icon: 'var(--sa-i-mic-blocked)' },
  silent: { title: "Didn't catch that", body: 'Tap the mic and try again.', icon: 'var(--sa-i-silent)' },
  unreadable: { title: 'Recording unreadable', body: 'Try again, or type instead.', icon: 'var(--sa-i-unreadable)' },
  tooLarge: { title: 'File too large', body: 'Upload a file under 25 MB.', icon: 'var(--sa-i-too-large)' },
  badType: { title: 'Unsupported file', body: 'Upload a WAV, MP3 or M4A file.', icon: 'var(--sa-i-unsupported)' },
  emptyFile: { title: 'Empty file', body: 'Pick a file that has audio in it.', icon: 'var(--sa-i-empty-file)' },
};
const OWN_NOTICES = new Set(Object.values(MSG));
// 3D models: ported from the v3 mockup (docs/superpowers/specs/assets/clay-ui/mockup-v3.html).
const MIC_COLORS = {  // lavender night
  base: 0x9C7FDB, dots: 0xDACAFA, band: 0xFFFFFF, collar: 0xF1EFF6, handle: 0x31353C,
  cap: 0x23262B, panel: 0x41464E, track: 0x24272C, knob: 0xF9CF52, button: 0xCDB8F2,
  lever: 0xFFFFFF, wing: 0xFFF8E8, tip: 0xFFE3A1,
};
const LIGHT = { green: 0x12C95F, amber: 0xFF9F12, sky: 0x1E9BFF, off: 0xB9BEC6, grey: 0xB4B9C0 };
const STATE_LIGHT = { listening: 'green', speaking: 'sky' };  // every other state: off (thinking hides the mic)
const RING_COLOR = { listening: 0x35C77E, speaking: 0x4FAEEB };
const STATUS_LIGHT = { live: LIGHT.green, catalog: LIGHT.amber, offline: LIGHT.grey };
const MIC_SCALE = 1.5;
// The magnifier shares the mic's camera; this places it where the mockup's own camera framed it.
const MAGNIFIER_PLACE = { scale: 1.07, position: [-0.08, -0.15, -0.16] };
const ROBOT_VIEW = { pad: 1.12, pitch: 0.12, yaw: -0.25 };
// The one frame drawn under prefers-reduced-motion: the lens sits over the middle bottle.
const STILL_T = Math.PI / 1.3;

const instances = new WeakMap();

export default function (component) {
  const { parentElement, data } = component;
  let hero = instances.get(parentElement);
  if (!hero) {
    hero = new Hero(parentElement);
    instances.set(parentElement, hero);
  }
  hero.bind(component);
  hero.update(data || {});
  return () => {
    // Called on unmount; a re-render with new data keeps the same element.
    window.setTimeout(() => {
      const host = parentElement.host || parentElement;
      if (!host.isConnected) {
        hero.destroy();
        instances.delete(parentElement);
      }
    }, 0);
  };
}

class Hero {
  constructor(root) {
    this.root = root;
    this.el = root.querySelector('.hero');
    this.q = (selector) => this.el.querySelector(selector);
    this.overlay = root.querySelector('.overlay');  // outside .frame, so it can cover the viewport
    this.returnFocus = null;
    this.state = 'idle';
    this.data = null;
    this.sent = null;
    this.speak = true;
    this.speakSet = false;
    this.turnId = undefined;
    this.status = 'live';
    this.level = 0;
    this.hover = 0;  // eases towards target: 1 while the mic is hovered or keyboard-focused
    this.target = 0;
    this.activeEase = 0;  // eases towards 1 while recording or speaking, so state changes never snap
    this.wingPhase = 0;  // accumulated wing-beat angle: the beat speeds up without jumping
    this.t = STILL_T;
    this.seen = new Map();  // canvas -> on screen
    this.listeners = [];
    this.wire();
    this.scene = null;
    this.initScene();
  }

  bind({ setTriggerValue, setStateValue }) {
    this.setTriggerValue = setTriggerValue;
    this.setStateValue = setStateValue;
  }

  // ------------------------------------------------------------------ data from Python
  update(data) {
    const first = this.data === null;
    this.data = data;
    const status = STATUS_LIGHT[data.status] ? data.status : 'live';
    this.status = status;
    this.el.classList.toggle('is-live', status === 'live');
    this.el.classList.toggle('is-catalog', status === 'catalog');
    this.el.classList.toggle('is-offline', status === 'offline');
    this.setRobot(status);
    this.el.classList.toggle('is-disabled', Boolean(data.disabled));
    this.q('.status-text').textContent = data.status_label || '';
    const hint = this.q('.status-hint');
    hint.textContent = data.hint || '';
    hint.hidden = !data.hint;
    if (first || !this.speakSet) {
      this.speak = data.speak !== false;
      this.renderSpeak();
    }
    this.renderPicks(data);
    this.syncControls();

    if (this.state === 'thinking' && this.sent !== null && (data.handled || 0) >= this.sent) {
      this.sent = null;
      if (data.error) {
        this.showNotice(data.error);
        this.setState('idle');
      } else if (data.audio && this.speak) {
        this.play(data.audio);
      } else {
        this.setState('idle');
      }
    } else if (this.state !== 'listening' && this.state !== 'thinking' && this.state !== 'speaking') {
      this.setState(data.disabled ? 'offline' : 'idle');
    }
  }

  renderPicks(data) {
    const picks = Array.isArray(data.picks) ? data.picks : [];
    const isNew = data.turn_id !== this.turnId;
    this.turnId = data.turn_id;
    const rows = this.q('.rows');
    const hasPicks = picks.length > 0;
    this.el.classList.toggle('is-empty', !hasPicks);  // the panel shows its empty state
    rows.hidden = !hasPicks;
    if (hasPicks && isNew) {
      rows.replaceChildren(...picks.map((pick) => this.pickRow(pick)));
    }
  }

  pickRow(pick) {
    // rank dot, name (cut with an ellipsis, full name on hover), rating, price
    const row = document.createElement('li');
    row.className = 'row is-new';
    row.dataset.rank = String(pick.rank);
    const cell = (className, text) => {
      const span = document.createElement('span');
      span.className = className;
      span.textContent = text;
      return span;
    };
    const rank = cell('rk', String(pick.rank));
    rank.setAttribute('aria-hidden', 'true');  // the <ol> already numbers the rows
    const title = cell('t ell', pick.title);
    title.title = pick.title;
    const rating = cell('st', `★ ${pick.rating}`);
    rating.setAttribute('role', 'img');
    rating.setAttribute('aria-label', `rated ${pick.rating}`);
    row.append(rank, title, rating, cell('p', pick.price));
    return row;
  }

  // ------------------------------------------------------------------ input
  wire() {
    const form = this.q('.ask');
    const field = this.q('.field');
    const file = this.q('.file');
    this.on(form, 'submit', (event) => {
      event.preventDefault();
      const text = field.value.trim();
      if (!text) return;
      field.value = '';
      this.send('ask', { text });
    });
    const mic = this.q('.mic-button');
    this.on(mic, 'click', () => this.toggleRecording());
    // Hovering the mic, or focusing it from the keyboard, wakes it up; a mouse click alone does not.
    let over = false;
    let focused = false;
    const aim = () => { this.target = over || focused ? 1 : 0; };
    this.on(mic, 'pointerenter', () => { over = true; aim(); });
    this.on(mic, 'pointerleave', () => { over = false; aim(); });
    this.on(mic, 'focus', () => { focused = mic.matches(':focus-visible'); aim(); });
    this.on(mic, 'blur', () => { focused = false; aim(); });
    this.on(this.q('.upload'), 'click', () => file.click());
    this.on(file, 'change', () => {
      const [picked] = file.files || [];
      file.value = '';
      if (picked) this.upload(picked);
    });
    this.on(this.q('.speak'), 'click', () => {
      this.speak = !this.speak;
      this.speakSet = true;
      this.renderSpeak();
      if (this.setStateValue) this.setStateValue('speak', this.speak);
      if (!this.speak && this.state === 'speaking') this.stopPlayback();
    });
    // The error dialog closes with "Got it", a click outside it, or Escape; Tab stays on "Got it".
    const overlay = this.overlay;
    const ok = overlay.querySelector('.ok');
    this.on(ok, 'click', () => this.hideNotice());
    this.on(overlay, 'click', (event) => {
      if (event.target === overlay) this.hideNotice();
    });
    this.on(document, 'keydown', (event) => {
      if (overlay.hidden) return;
      if (event.key === 'Escape') {
        event.preventDefault();
        this.hideNotice();
      } else if (event.key === 'Tab') {
        event.preventDefault();
        ok.focus();
      }
    });
  }

  on(target, name, handler) {
    target.addEventListener(name, handler);
    this.listeners.push(() => target.removeEventListener(name, handler));
  }

  renderSpeak() {
    const button = this.q('.speak');
    button.setAttribute('aria-pressed', String(this.speak));
    button.setAttribute('aria-label', this.speak ? 'Spoken answers on' : 'Spoken answers off');
    button.querySelector('.ico').style.setProperty('--sa-i', this.speak ? ICON.speakerOn : ICON.speakerOff);
  }

  busy() {
    return this.state === 'thinking' || Boolean(this.data && this.data.disabled);
  }

  send(name, payload, { fromRecording = false } = {}) {
    if (this.busy() || !this.setTriggerValue) return;
    if (!fromRecording && (this.state === 'listening' || this.starting)) this.cancelRecording();
    this.hideNotice();
    this.ensureAudio();
    this.sent = ((this.data && this.data.handled) || 0) + 1;
    this.setState('thinking');
    this.setTriggerValue(name, payload);
  }

  async upload(file) {
    if (this.busy()) return;
    const extension = (file.name.split('.').pop() || '').toLowerCase();
    const mime = UPLOAD_MIME[extension];
    if (!mime) return this.showNotice(MSG.badType);
    if (file.size === 0) return this.showNotice(MSG.emptyFile);
    if (file.size > MAX_UPLOAD_BYTES) return this.showNotice(MSG.tooLarge);
    this.send('audio', { b64: await toBase64(file), mime, source: 'upload' });
  }

  // ------------------------------------------------------------------ recording
  toggleRecording() {
    if (this.state === 'listening') return this.stopRecording();
    if (this.busy() || this.starting) return undefined;
    if (this.state === 'speaking') this.stopPlayback();  // tapping the mic interrupts the answer
    return this.startRecording();
  }

  async startRecording() {
    this.hideNotice();
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || !window.MediaRecorder) {
      return this.showNotice(MSG.micBlocked);
    }
    this.starting = true;
    this.discard = false;
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
      });
    } catch (error) {
      this.starting = false;
      return this.showNotice(MSG.micBlocked);
    }
    this.starting = false;
    if (this.discard || this.destroyed || this.state !== 'idle') {
      // The user typed, or the page moved on, while the permission prompt was open.
      stream.getTracks().forEach((track) => track.stop());
      return undefined;
    }
    this.stream = stream;
    const context = this.ensureAudio();
    if (context) {
      this.inputAnalyser = context.createAnalyser();
      this.inputAnalyser.fftSize = 512;
      this.inputSource = context.createMediaStreamSource(stream);
      this.inputSource.connect(this.inputAnalyser);
    }
    this.chunks = [];
    this.recorder = new MediaRecorder(this.stream);
    this.recorder.addEventListener('dataavailable', (event) => {
      if (event.data && event.data.size) this.chunks.push(event.data);
    });
    this.recorder.addEventListener('stop', () => this.finishRecording());
    this.recorder.start();
    this.setState('listening');
    this.recordTimer = window.setTimeout(() => this.stopRecording(), MAX_RECORD_MS);
    return undefined;
  }

  stopRecording() {
    window.clearTimeout(this.recordTimer);
    if (this.recorder && this.recorder.state === 'recording') this.recorder.stop();
    if (this.stream) this.stream.getTracks().forEach((track) => track.stop());
    if (this.inputSource) this.inputSource.disconnect();
    this.stream = null;
    this.inputSource = null;
    this.inputAnalyser = null;
  }

  cancelRecording() {
    // Typing while recording drops the recording.
    this.discard = true;
    this.stopRecording();
  }

  async finishRecording() {
    const blob = new Blob(this.chunks || [], { type: (this.recorder && this.recorder.mimeType) || 'audio/webm' });
    this.chunks = [];
    if (this.discard || this.state !== 'listening') return undefined;
    if (blob.size < MIN_RECORDING_BYTES) {
      this.setState('idle');
      return this.showNotice(MSG.silent);
    }
    try {
      const wav = await toWav16k(blob, this.ensureAudio());
      const b64 = await toBase64(new Blob([wav], { type: 'audio/wav' }));
      if (this.discard || this.state !== 'listening') return undefined;
      this.send('audio', { b64, mime: 'audio/wav', source: 'mic' }, { fromRecording: true });
    } catch (error) {
      this.setState('idle');
      this.showNotice(MSG.unreadable);
    }
    return undefined;
  }

  // ------------------------------------------------------------------ playback
  ensureAudio() {
    if (!this.audioContext) {
      const Context = window.AudioContext || window.webkitAudioContext;
      if (!Context) return null;
      this.audioContext = new Context();
    }
    if (this.audioContext.state === 'suspended') this.audioContext.resume().catch(() => {});
    return this.audioContext;
  }

  async play(audio) {
    const context = this.ensureAudio();
    if (!context) return this.setState('idle');
    try {
      const bytes = Uint8Array.from(atob(audio.b64), (c) => c.charCodeAt(0));
      const buffer = await context.decodeAudioData(bytes.buffer);
      this.stopPlayback();
      const source = context.createBufferSource();
      source.buffer = buffer;
      this.outputAnalyser = context.createAnalyser();
      this.outputAnalyser.fftSize = 512;
      source.connect(this.outputAnalyser).connect(context.destination);
      source.addEventListener('ended', () => {
        if (this.player === source) {
          this.player = null;
          this.outputAnalyser = null;
          this.setState('idle');
        }
      });
      this.player = source;
      source.start();
      this.setState('speaking');
    } catch (error) {
      this.setState('idle');
    }
    return undefined;
  }

  stopPlayback() {
    if (this.player) {
      const player = this.player;
      this.player = null;
      try { player.stop(); } catch (error) { /* already stopped */ }
    }
    this.outputAnalyser = null;
    if (this.state === 'speaking') this.setState('idle');
  }

  measureLevel() {
    const analyser = this.state === 'speaking' ? this.outputAnalyser : this.inputAnalyser;
    if (!analyser) {
      this.level *= 0.9;
      return;
    }
    const samples = new Uint8Array(analyser.fftSize);
    analyser.getByteTimeDomainData(samples);
    let sum = 0;
    for (const value of samples) sum += ((value - 128) / 128) ** 2;
    const rms = Math.min(1, Math.sqrt(sum / samples.length) * 4);
    this.level += (rms - this.level) * 0.35;
  }

  // ------------------------------------------------------------------ state and notices
  syncControls() {
    const locked = Boolean(this.data && this.data.disabled) || this.state === 'thinking';
    for (const control of this.el.querySelectorAll('.ask button, .ask input')) control.disabled = locked;
  }

  setState(state) {
    this.state = state;
    this.el.dataset.state = state;
    this.syncControls();
    this.q('.talk-text').textContent = TALK[state] || TALK.idle;
    this.q('.mic-button').setAttribute('aria-label', state === 'listening' ? 'Stop recording' : 'Record your request');
    this.syncScene();
    if (REDUCED.matches) this.renderOnce();
  }

  showNotice(notice) {
    // A dialog in the middle of the viewport; it stays until the user closes it.
    const overlay = this.overlay;
    overlay.querySelector('.notice-title').textContent = notice.title || '';
    overlay.querySelector('.notice-body').textContent = notice.body || '';
    const icon = OWN_NOTICES.has(notice) ? notice.icon : ICON.noAnswer;
    overlay.querySelector('.mi .ico').style.setProperty('--sa-i', icon);
    if (overlay.hidden) {
      // Focus inside the shadow root shows up on the root; document.activeElement is the host.
      this.returnFocus = this.root.activeElement || document.activeElement;
      overlay.hidden = false;
    }
    overlay.querySelector('.ok').focus();
  }

  hideNotice() {
    const overlay = this.overlay;
    if (overlay.hidden) return;
    overlay.hidden = true;
    const target = this.returnFocus;
    this.returnFocus = null;
    if (target && target.isConnected && typeof target.focus === 'function') target.focus();
  }

  // ------------------------------------------------------------------ 3D: mic, magnifier, robot
  async initScene() {
    const canvas = this.q('.mic3d');
    let THREE;
    let RoomEnvironment;
    let RoundedBoxGeometry;
    try {
      // The component JS runs from a blob: URL, where root-relative specifiers do not resolve.
      [THREE, { RoomEnvironment }, { RoundedBoxGeometry }] = await Promise.all([
        import(new URL(THREE_URL, window.location.origin).href),
        import(new URL(ROOM_URL, window.location.origin).href),
        import(new URL(ROUNDED_URL, window.location.origin).href),
      ]);
    } catch (error) {
      return this.useFallback();
    }
    if (this.destroyed) return undefined;
    const stage = createStage(THREE, RoomEnvironment, canvas);
    if (!stage) return this.useFallback();
    const camera = new THREE.PerspectiveCamera(30, 1, 0.1, 100);
    camera.position.set(0, 0.6, 9.4);
    camera.lookAt(0, 0.05, 0);

    // The mic and the magnifier share one scene and one camera; the state decides which shows.
    const root = new THREE.Group();
    stage.scene.add(root);
    const mic = buildMic(THREE, RoundedBoxGeometry);
    mic.g.scale.setScalar(MIC_SCALE);
    mic.g.position.y = -1.6 * MIC_SCALE;
    root.add(mic.g);
    const rings = [0, 1, 2].map(() => {
      const ring = new THREE.Mesh(
        new THREE.TorusGeometry(0.62, 0.016, 10, 96),
        new THREE.MeshBasicMaterial({ color: RING_COLOR.listening, transparent: true, opacity: 0 }),
      );
      root.add(ring);
      return ring;
    });
    const magnifier = buildMagnifier(THREE, RoundedBoxGeometry);
    magnifier.root.scale.setScalar(MAGNIFIER_PLACE.scale);
    magnifier.root.position.set(...MAGNIFIER_PLACE.position);
    root.add(magnifier.root);

    this.scene = {
      THREE, RoomEnvironment, RoundedBoxGeometry, ...stage, camera, root, mic, rings, magnifier,
      robot: null, clock: new THREE.Clock(), tmp: new THREE.Vector3(),
    };
    this.initRobot();
    this.syncScene();
    const canvases = [canvas, this.q('.status3d')];
    this.resizeObserver = new ResizeObserver(() => this.resize());
    this.intersection = new IntersectionObserver((entries) => {
      for (const entry of entries) this.seen.set(entry.target, entry.isIntersecting);
    });
    for (const target of canvases) {
      this.resizeObserver.observe(target);
      this.intersection.observe(target);
    }
    this.resize();
    this.on(REDUCED, 'change', () => this.loop());
    this.loop();
    return undefined;
  }

  initRobot() {
    // The status robot: its own small canvas and renderer, drawn by the same loop as the mic.
    const canvas = this.q('.status3d');
    const { THREE, RoomEnvironment } = this.scene;
    const stage = createStage(THREE, RoomEnvironment, canvas);
    if (!stage) {
      canvas.hidden = true;
      return;
    }
    this.scene.robot = { ...stage, camera: new THREE.PerspectiveCamera(30, 1, 0.1, 100), model: null, status: null };
    this.setRobot(this.status);
  }

  setRobot(status) {
    const robot = this.scene && this.scene.robot;
    if (!robot || robot.status === status) return;
    const { THREE, RoundedBoxGeometry } = this.scene;
    const fitted = robot.model !== null;
    if (robot.model) {
      robot.scene.remove(robot.model.root);
      disposeTree(robot.model.root);
    }
    robot.model = buildRobot(THREE, RoundedBoxGeometry, status);
    robot.status = status;
    robot.scene.add(robot.model.root);
    if (!fitted) fitCamera(THREE, robot.camera, robot.model, this.q('.status3d'), ROBOT_VIEW);
    if (REDUCED.matches) this.renderOnce();
  }

  syncScene() {
    // Lights, switches, rings and which model shows follow the state; nothing is rebuilt.
    if (!this.scene) return;
    const { mic, rings, magnifier } = this.scene;
    const state = this.state;
    const thinking = state === 'thinking';
    mic.g.visible = !thinking;
    magnifier.root.visible = thinking;
    for (const ring of rings) {
      ring.visible = !thinking;
      ring.material.color.setHex(state === 'speaking' ? RING_COLOR.speaking : RING_COLOR.listening);
    }
    const lit = STATE_LIGHT[state];
    for (const light of mic.lights) {
      light.material.color.setHex(lit ? LIGHT[lit] : LIGHT.off);
      light.material.emissive.setHex(lit ? LIGHT[lit] : 0x000000);
      light.material.emissiveIntensity = lit ? 0.85 : 0;
    }
    const up = state === 'listening';
    mic.knob.position.y = up ? 0.075 : -0.075;
    mic.lever.position.y = up ? 0.045 : -0.005;
    mic.lever.rotation.x = up ? Math.PI / 2 - 0.65 : Math.PI / 2 + 0.65;
  }

  useFallback() {
    const image = this.q('.mic-fallback');
    image.src = FALLBACK_URL;
    image.hidden = false;
    this.q('.mic3d').hidden = true;
    this.q('.status3d').hidden = true;  // the pill and its dot still show the status
  }

  resize() {
    if (!this.scene) return;
    const fit = (canvas, renderer, camera) => {
      const width = canvas.clientWidth || 1;
      const height = canvas.clientHeight || 1;
      renderer.setSize(width, height, false);
      camera.aspect = width / height;
      camera.updateProjectionMatrix();
    };
    fit(this.q('.mic3d'), this.scene.renderer, this.scene.camera);
    const { robot } = this.scene;
    if (robot) fit(this.q('.status3d'), robot.renderer, robot.camera);
    this.renderOnce();
  }

  loop() {
    window.cancelAnimationFrame(this.frameId);
    if (!this.scene) return;
    if (REDUCED.matches) {
      this.renderOnce();
      return;
    }
    const tick = () => {
      this.frameId = window.requestAnimationFrame(tick);
      if (document.hidden) return;
      this.measureLevel();
      const t = this.scene.clock.getElapsedTime() + STILL_T;
      const dt = Math.min(Math.max(t - this.t, 0), 0.1);  // no leap after a hidden tab
      this.t = t;
      this.hover += (this.target - this.hover) * 0.12;
      this.activeEase += ((this.active ? 1 : 0) - this.activeEase) * 0.12;
      this.wingPhase += dt * (7 + 4 * this.activeEase);
      this.draw(true);
    };
    tick();
  }

  renderOnce() {
    if (!this.scene) return;
    if (REDUCED.matches) {
      this.t = STILL_T;
      this.activeEase = this.active ? 1 : 0;
    }
    this.draw(false);
  }

  get active() {
    return this.state === 'listening' || this.state === 'speaking';
  }

  draw(onlyVisible) {
    const { renderer, scene, camera, robot } = this.scene;
    const shows = (selector) => !onlyVisible || this.seen.get(this.q(selector)) !== false;
    if (shows('.mic3d')) {
      this.animate(this.t);
      renderer.render(scene, camera);
    }
    if (robot && shows('.status3d')) {
      robot.model.update(this.t);
      robot.renderer.render(robot.scene, robot.camera);
    }
  }

  animate(t) {
    // Idle and not hovered: perfectly still. Hover or focus: float, grow 4%, slow wing beats.
    // Recording or speaking: float, fast wing beats, the head bounces with the real volume.
    const { root, mic, rings, magnifier, tmp } = this.scene;
    const state = this.state;
    if (state === 'thinking') {
      magnifier.update(t);
      return;
    }
    const hover = this.hover;
    const active = this.active;
    // amp and the beat speed ease with activeEase, so the end of an answer never snaps the mic.
    const amp = Math.max(this.activeEase, hover);
    const moving = amp > 0.01;
    mic.float.position.y = 1.6 + Math.sin(t * 1.8) * 0.07 * amp;
    mic.g.scale.setScalar(MIC_SCALE * (1 + hover * 0.04));
    // The beat fades with amp, so the wings ease to rest when the pointer leaves or playback ends.
    for (const wing of mic.wings) wing.rotation.y = wing.userData.side * (0.12 + (moving ? Math.sin(this.wingPhase) * 0.28 * amp : 0));
    const beat = state === 'speaking' ? this.level * 0.12 : state === 'listening' ? this.level * 0.06 : 0;
    mic.head.scale.set(1 + beat, 1 - beat * 0.6, 1 + beat);
    mic.head.getWorldPosition(tmp);
    root.worldToLocal(tmp);
    rings.forEach((ring, index) => {
      const k = (t * 0.6 + index / 3) % 1;
      ring.position.copy(tmp);
      ring.scale.setScalar((0.9 + k * 0.8) * MIC_SCALE * 0.85);
      ring.material.opacity = active ? (1 - k) * 0.5 : 0;
    });
  }

  destroy() {
    this.destroyed = true;
    window.cancelAnimationFrame(this.frameId);
    window.clearTimeout(this.recordTimer);
    this.stopRecording();
    this.stopPlayback();
    this.listeners.forEach((off) => off());
    if (this.resizeObserver) this.resizeObserver.disconnect();
    if (this.intersection) this.intersection.disconnect();
    if (this.scene) {
      this.scene.renderer.dispose();
      if (this.scene.robot) this.scene.robot.renderer.dispose();
    }
    if (this.audioContext) this.audioContext.close().catch(() => {});
    this.scene = null;
  }
}

// -------------------------------------------------------------------- 3D stage helpers
function createStage(THREE, RoomEnvironment, canvas) {
  // A transparent renderer with the mockup's soft studio light; null when WebGL is unavailable.
  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
  } catch (error) {
    return null;
  }
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.02;
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  const scene = new THREE.Scene();
  const pmrem = new THREE.PMREMGenerator(renderer);
  scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
  pmrem.dispose();
  scene.environmentIntensity = 0.6;
  const key = new THREE.DirectionalLight(0xFFF6EC, 2.1);
  key.position.set(-2.5, 7, 4.5);
  scene.add(key);
  const sun = new THREE.DirectionalLight(0xFFAE73, 1.3);
  sun.position.set(5, 2.5, -1.5);
  scene.add(sun);
  scene.add(new THREE.HemisphereLight(0xFFF4E4, 0xE8D9F0, 0.9));
  return { renderer, scene };
}

function fitCamera(THREE, camera, model, canvas, { pad, pitch, yaw }) {
  // The mockup's makeStage framing, computed once: fit the model's box, then pitch and yaw.
  const width = canvas.clientWidth || 108;
  const height = canvas.clientHeight || 100;
  model.update(1.7);
  model.root.updateMatrixWorld(true);
  const box = new THREE.Box3().setFromObject(model.root);
  const size = box.getSize(new THREE.Vector3());
  const center = box.getCenter(new THREE.Vector3());
  const v = THREE.MathUtils.degToRad(30);
  const h = 2 * Math.atan(Math.tan(v / 2) * (width / height));
  const d = Math.max(size.y / 2 / Math.tan(v / 2), size.x / 2 / Math.tan(h / 2)) * pad + size.z / 2;
  camera.aspect = width / height;
  camera.position.set(center.x + Math.sin(yaw) * d, center.y + d * pitch, center.z + Math.cos(yaw) * d);
  camera.lookAt(center);
  camera.updateProjectionMatrix();
}

function disposeTree(root) {
  root.traverse((node) => {
    if (node.isMesh) {
      node.geometry.dispose();
      node.material.dispose();
    }
  });
}

// -------------------------------------------------------------------- models
function kit(THREE, RoundedBoxGeometry) {
  // Clay materials and mesh helpers; each model gets its own set, so it can be disposed whole.
  const clay = (color, extra = {}) => new THREE.MeshPhysicalMaterial({
    color, roughness: 0.4, metalness: 0, clearcoat: 0.5, clearcoatRoughness: 0.3,
    sheen: 0.6, sheenRoughness: 0.6, sheenColor: new THREE.Color(0xFFFFFF), ...extra,
  });
  const spheres = new Map();
  const sphere = (r) => {
    const key = r.toFixed(3);
    if (!spheres.has(key)) spheres.set(key, new THREE.SphereGeometry(r, 40, 40));
    return spheres.get(key);
  };
  const rbox = (w, h, d, r = 0.05) => new RoundedBoxGeometry(w, h, d, 5, r);
  const add = (parent, geometry, material, position = [0, 0, 0], scale = [1, 1, 1], rotation = [0, 0, 0]) => {
    const mesh = new THREE.Mesh(geometry, material);
    mesh.position.set(...position);
    mesh.scale.set(...scale);
    mesh.rotation.set(...rotation);
    parent.add(mesh);
    return mesh;
  };
  const lamp = (color, on, k = 0.85) => new THREE.MeshPhysicalMaterial({
    color, emissive: on ? color : 0x000000, emissiveIntensity: on ? k : 0, roughness: 0.18, clearcoat: 1,
  });
  const ink = () => new THREE.MeshPhysicalMaterial({ color: 0x23262B, roughness: 0.14, clearcoat: 1, clearcoatRoughness: 0.05 });
  const blush = () => clay(0xF5998B, { transparent: true, opacity: 0.55, clearcoat: 0, sheen: 0 });
  return { THREE, clay, sphere, rbox, add, lamp, ink, blush };
}

function buildMic(THREE, RoundedBoxGeometry) {
  const { clay, sphere, rbox, add, lamp } = kit(THREE, RoundedBoxGeometry);
  const C = MIC_COLORS;
  const g = new THREE.Group();
  const float = new THREE.Group();
  float.position.y = 1.6;
  g.add(float);
  const body = new THREE.Group();
  body.rotation.z = -0.2;  // a fixed tilt; the mic never turns
  body.scale.setScalar(0.95);
  float.add(body);

  // Knit-mesh ball head: a darker core under a skin of small dots.
  const head = new THREE.Group();
  head.position.y = 0.52;
  body.add(head);
  const R = 0.5;
  add(head, sphere(R * 0.97), clay(C.base, { roughness: 0.6, clearcoat: 0.2 }));
  const count = 1400;
  const dots = new THREE.InstancedMesh(sphere(0.021), clay(C.dots, { roughness: 0.45, clearcoat: 0.6 }), count);
  const matrix = new THREE.Matrix4();
  for (let i = 0; i < count; i += 1) {
    const y = 1 - ((i + 0.5) * 2) / count;
    const r = Math.sqrt(1 - y * y);
    const a = i * 2.39996323;
    matrix.makeTranslation(Math.cos(a) * r * R, y * R, Math.sin(a) * r * R);
    dots.setMatrixAt(i, matrix);
  }
  head.add(dots);

  add(body, new THREE.TorusGeometry(0.4, 0.085, 24, 96), clay(C.band, { clearcoat: 0.9, roughness: 0.25 }), [0, 0.2, 0], [1, 1, 1], [Math.PI / 2, 0, 0]);
  add(body, new THREE.CylinderGeometry(0.3, 0.25, 0.16, 48), clay(C.collar), [0, 0.1, 0]);
  add(body, new THREE.CylinderGeometry(0.23, 0.15, 1.0, 48), clay(C.handle, { clearcoat: 0.85, roughness: 0.3 }), [0, -0.47, 0]);
  add(body, new THREE.SphereGeometry(0.15, 32, 16, 0, Math.PI * 2, Math.PI / 2, Math.PI / 2), clay(C.cap, { clearcoat: 0.85 }), [0, -0.97, 0]);

  // Control panel on the front of the handle: 3 lights, a slide switch, a toggle and a push button.
  // Built in the idle position; syncScene moves the lights and switches with the state.
  const panel = new THREE.Group();
  panel.position.set(0, -0.43, 0.165);
  panel.rotation.x = 0.08;
  body.add(panel);
  add(panel, rbox(0.3, 0.62, 0.1, 0.045), clay(C.panel, { clearcoat: 0.9, roughness: 0.25 }));
  const lights = [-0.085, 0, 0.085].map((x) => add(panel, sphere(0.032), lamp(LIGHT.off, false), [x, 0.225, 0.05], [1, 1, 0.7]));
  add(panel, rbox(0.09, 0.25, 0.03, 0.04), clay(C.track, { roughness: 0.55, clearcoat: 0.2 }), [-0.06, 0.0, 0.052]);
  const knob = add(panel, rbox(0.078, 0.085, 0.06, 0.03), clay(C.knob, { clearcoat: 1, roughness: 0.2 }), [-0.06, -0.075, 0.07]);
  add(panel, rbox(0.075, 0.13, 0.03, 0.035), clay(C.track, { roughness: 0.55, clearcoat: 0.2 }), [0.075, 0.02, 0.052]);
  const lever = add(panel, new THREE.CapsuleGeometry(0.019, 0.075, 6, 12), clay(C.lever, { clearcoat: 1, roughness: 0.2 }), [0.075, -0.005, 0.095], [1, 1, 1], [Math.PI / 2 + 0.65, 0, 0]);
  add(panel, new THREE.CylinderGeometry(0.06, 0.06, 0.04, 40), clay(C.button, { clearcoat: 1, roughness: 0.2 }), [0, -0.215, 0.06], [1, 1, 1], [Math.PI / 2, 0, 0]);

  // Two soft lobes per wing, pivoting at the handle.
  const wingMaterial = clay(C.wing, { roughness: 0.45, sheen: 1, clearcoat: 0.5, emissive: C.wing, emissiveIntensity: 0.25 });
  const tipMaterial = clay(C.tip, { roughness: 0.45, sheen: 1, clearcoat: 0.5, emissive: C.tip, emissiveIntensity: 0.2 });
  const wings = [-1, 1].map((side) => {
    const wing = new THREE.Group();
    wing.position.set(side * 0.22, -0.14, -0.06);
    body.add(wing);
    add(wing, sphere(0.34), wingMaterial, [side * 0.46, 0.12, 0], [1.3, 0.8, 0.42], [0, 0, side * 0.3]);
    add(wing, sphere(0.27), tipMaterial, [side * 0.38, -0.22, -0.03], [1.25, 0.72, 0.4], [0, 0, -side * 0.2]);
    wing.userData.side = side;
    return wing;
  });
  return { g, float, body, head, wings, panel, lights, knob, lever };
}

function bottle({ THREE, clay, add }, color, s = 1) {
  const g = new THREE.Group();
  add(g, new THREE.CapsuleGeometry(0.17 * s, 0.26 * s, 8, 28), clay(color, { clearcoat: 0.8, roughness: 0.3 }));
  add(g, new THREE.CylinderGeometry(0.175 * s, 0.175 * s, 0.13 * s, 36, 1, true), clay(0xFFFFFF, { side: THREE.DoubleSide }), [0, -0.03 * s, 0]);
  add(g, new THREE.CylinderGeometry(0.07 * s, 0.085 * s, 0.08 * s, 24), clay(0xF3F3F6), [0, 0.3 * s, 0]);
  add(g, new THREE.CylinderGeometry(0.1 * s, 0.1 * s, 0.1 * s, 28), clay(0xFFFFFF, { clearcoat: 1 }), [0, 0.38 * s, 0]);
  return g;
}

function buildMagnifier(THREE, RoundedBoxGeometry) {
  // "Searching the catalog": a yellow magnifier sweeps over mint, lilac and peach bottles on a
  // sand shelf; the bottle under the lens grows 18% and lifts a little.
  const k = kit(THREE, RoundedBoxGeometry);
  const { clay, rbox, add } = k;
  const root = new THREE.Group();
  add(root, rbox(2.5, 0.14, 0.8, 0.06), clay(0xE7E1D6), [0, -0.66, 0]);
  const bottles = [0x7FD1B9, 0xCDB8F2, 0xF6A283].map((color, i) => {
    const b = bottle(k, color);
    b.position.set((i - 1) * 0.74, -0.2, 0);
    b.userData.x0 = (i - 1) * 0.74;
    root.add(b);
    return b;
  });
  const lens = new THREE.Group();
  lens.position.set(0, 0.5, 0.6);
  root.add(lens);
  add(lens, new THREE.TorusGeometry(0.44, 0.09, 24, 80), clay(0xF9CF52, { clearcoat: 0.9, roughness: 0.25 }));
  add(lens, new THREE.CylinderGeometry(0.43, 0.43, 0.04, 64), new THREE.MeshPhysicalMaterial({ color: 0xDDF2FF, transparent: true, opacity: 0.3, roughness: 0.05, clearcoat: 1 }), [0, 0, 0], [1, 1, 1], [Math.PI / 2, 0, 0]);
  add(lens, new THREE.CapsuleGeometry(0.045, 0.17, 6, 12), new THREE.MeshBasicMaterial({ color: 0xFFFFFF, transparent: true, opacity: 0.85 }), [-0.17, 0.17, 0.04], [1, 1, 0.4], [0, 0, 0.75]);
  add(lens, new THREE.CylinderGeometry(0.1, 0.1, 0.13, 24), clay(0xF3F3F6, { clearcoat: 0.8 }), [0.35, -0.35, 0], [1, 1, 1], [0, 0, Math.PI / 4]);
  add(lens, new THREE.CapsuleGeometry(0.088, 0.5, 8, 20), k.ink(), [0.56, -0.56, 0], [1, 1, 1], [0, 0, Math.PI / 4]);
  return {
    root,
    update(t) {
      lens.position.x = Math.sin(t * 1.3) * 0.74;
      lens.position.y = 0.5 + Math.abs(Math.cos(t * 1.3)) * 0.05;
      lens.rotation.z = -Math.sin(t * 1.3) * 0.1;
      for (const b of bottles) {
        const near = Math.max(0, 1 - Math.abs(b.userData.x0 - lens.position.x) / 0.6);
        b.scale.setScalar(1 + near * 0.18);
        b.position.y = -0.2 + near * 0.1;
      }
    },
  };
}

function buildRobot(THREE, RoundedBoxGeometry, status) {
  // The status robot: its screen face is the status light. live: green round eyes and a smile,
  // blinking every 4.4 s; catalog: amber flat eyes; offline: grey closed eyes, not lit.
  const { clay, sphere, rbox, add, lamp, ink, blush } = kit(THREE, RoundedBoxGeometry);
  const s = STATUS_LIGHT[status] ? status : 'live';
  const root = new THREE.Group();
  const on = s !== 'offline';
  add(root, rbox(1.16, 0.94, 0.86, 0.32), clay(0xF5F2FC, { clearcoat: 0.8, roughness: 0.3 }));
  add(root, rbox(0.86, 0.56, 0.07, 0.15), ink(), [0, -0.02, 0.425]);
  const eyeMaterial = lamp(STATUS_LIGHT[s], on, 0.9);
  const eyeScale = s === 'offline' ? [1.2, 0.18, 0.5] : s === 'catalog' ? [1.25, 0.55, 0.5] : [1, 1, 0.5];
  const eyes = [-1, 1].map((side) => add(root, new THREE.CapsuleGeometry(0.055, s === 'catalog' ? 0.0 : 0.07, 6, 14), eyeMaterial, [side * 0.19, 0.04, 0.47], eyeScale));
  if (s === 'live') add(root, new THREE.TorusGeometry(0.075, 0.018, 10, 28, Math.PI), eyeMaterial, [0, -0.11, 0.47], [1, 0.8, 1], [0, 0, Math.PI]);
  else add(root, new THREE.CapsuleGeometry(0.016, 0.09, 6, 12), eyeMaterial, [0, -0.13, 0.47], [1, 1, 1], [0, 0, Math.PI / 2]);
  const cheek = blush();
  for (const side of [-1, 1]) {
    add(root, new THREE.CylinderGeometry(0.13, 0.13, 0.12, 32), clay(0xF6A283, { clearcoat: 0.8 }), [side * 0.62, -0.02, 0], [1, 1, 1], [0, 0, Math.PI / 2]);
    add(root, sphere(0.06), cheek, [side * 0.4, -0.3, 0.42], [1, 0.6, 0.3]);
  }
  add(root, new THREE.CylinderGeometry(0.022, 0.022, 0.24, 12), clay(0xC9CDD3), [0, 0.58, 0]);
  const ball = add(root, sphere(0.085), clay(0xF6A283, { clearcoat: 1 }), [0, 0.74, 0]);
  return {
    root,
    update(t) {
      ball.position.y = 0.74 + Math.sin(t * 2.2) * 0.02;
      if (s === 'live') for (const eye of eyes) eye.scale.y = (t % 4.4) < 0.12 ? 0.2 : 1;
    },
  };
}

// -------------------------------------------------------------------- audio helpers
async function toWav16k(blob, context) {
  const decoder = context || new (window.AudioContext || window.webkitAudioContext)();
  const decoded = await decoder.decodeAudioData(await blob.arrayBuffer());
  const frames = Math.max(1, Math.ceil(decoded.duration * ASR_RATE));
  const offline = new OfflineAudioContext(1, frames, ASR_RATE);
  const source = offline.createBufferSource();
  source.buffer = decoded;
  source.connect(offline.destination);
  source.start();
  const rendered = await offline.startRendering();
  return encodeWav(rendered.getChannelData(0), ASR_RATE);
}

function encodeWav(samples, rate) {
  const buffer = new ArrayBuffer(44 + samples.length * 2);
  const view = new DataView(buffer);
  const text = (offset, value) => { for (let i = 0; i < value.length; i += 1) view.setUint8(offset + i, value.charCodeAt(i)); };
  text(0, 'RIFF');
  view.setUint32(4, 36 + samples.length * 2, true);
  text(8, 'WAVE');
  text(12, 'fmt ');
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, rate, true);
  view.setUint32(28, rate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  text(36, 'data');
  view.setUint32(40, samples.length * 2, true);
  for (let i = 0; i < samples.length; i += 1) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7FFF, true);
  }
  return buffer;
}

function toBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.addEventListener('load', () => resolve(String(reader.result).split(',')[1] || ''));
    reader.addEventListener('error', () => reject(reader.error));
    reader.readAsDataURL(blob);
  });
}
