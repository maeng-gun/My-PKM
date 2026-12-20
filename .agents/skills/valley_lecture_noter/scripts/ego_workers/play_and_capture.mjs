// Play Bitmovin player in isolated TaskSpace, verify playbackRate, and capture cropped player frames.
// Streams JSON events on stdout so Python can synchronize WASAPI Process Loopback recording.

const fs = await import("node:fs/promises");
const path = await import("node:path");

const jobFile = globalThis.__VLN_JOB_FILE;
if (!jobFile) {
  console.error(JSON.stringify({ ok: false, error: "Missing globalThis.__VLN_JOB_FILE" }));
  process.exit(1);
}

const job = JSON.parse(await fs.readFile(jobFile, "utf8"));
const spaceName = job.taskSpaceName || "valley-lecture-noter";
const targetUrl = job.url;
const desiredRate = Number(job.playbackRate || 1.0);
const captureIntervalSec = Math.max(2, Number(job.captureIntervalSec || 10));
const bufferingTimeoutSec = Math.max(15, Number(job.bufferingTimeoutSec || 90));
const testSeconds = Number(job.testSeconds || 0); // video seconds to capture (0 = full lecture)
const startAtSec = Number(job.startAtSec || 0);
const captureScreenshots = Boolean(job.captureScreenshots); // default false: DRM-safe audio-first mode
const rawFramesDir = job.rawFramesDir;
const manifestPath = job.manifestPath;

await fs.mkdir(rawFramesDir, { recursive: true });
await fs.mkdir(path.dirname(manifestPath), { recursive: true });

function emit(obj) {
  console.log(JSON.stringify(obj));
}

async function acquireSpace(name) {
  const entry = (await listTaskSpaces()).find((s) => s.name === name);
  if (!entry) return await createTaskSpace(name);
  if (entry.ownership === "user") return await claimTaskSpace(name);
  if (entry.ownership === "agentDelegatedToUser") return await takeOverTaskSpace(name);
  return await useTaskSpace(name);
}

const task = await acquireSpace(spaceName);
const page = task.page("p1");

// Ensure we are on the target lecture page
const curUrl = await page.url();
if (targetUrl && (!curUrl || !curUrl.includes(targetUrl.split("?")[0]))) {
  await page.goto(targetUrl);
}

if ((await page.url()).includes("/login")) {
  emit({ event: "ERROR", error: "AUTH_REQUIRED" });
  process.exit(2);
}

// Wait for player container & video
await page.waitForFunction(
  () => Boolean(document.querySelector(".bitmovinplayer-container") || document.querySelector("video")),
  undefined,
  { timeout: 25000 },
);

// Scroll player neatly into view
await page.evaluate(() => {
  const el = document.querySelector(".bitmovinplayer-container") || document.querySelector("video");
  if (el) el.scrollIntoView({ behavior: "instant", block: "center" });
});
await page.waitForTimeout(500);

// Try clicking Bitmovin big play button (real user gesture helps autoplay policy)
const clickedPlay = await page.evaluate(() => {
  const selectors = [
    ".bmpui-ui-hugeplaybacktogglebutton",
    ".bmpui-ui-playbacktogglebutton",
    "button[aria-label*='Play' i]",
    "button[aria-label*='재생']",
  ];
  for (const sel of selectors) {
    const btn = document.querySelector(sel);
    if (btn && btn.offsetParent !== null) {
      btn.click();
      return sel;
    }
  }
  return null;
});

// Fallback direct click on player center if needed
if (!clickedPlay) {
  const rect = await page.evaluate(() => {
    const el = document.querySelector(".bitmovinplayer-container") || document.querySelector("video");
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) };
  });
  if (rect) {
    await page.mouse.click(rect.x, rect.y, { label: "start lecture video playback" });
  }
}

await page.waitForTimeout(1000);

// Ensure unmuted, volume=1.0, seek if needed, apply playbackRate, and trigger play()
async function ensurePlayingAndRate(rate, seekSec) {
  return await page.evaluate(
    async ({ desiredRate, seekSec }) => {
      const v = document.querySelector("video");
      if (!v) return { ok: false, error: "NO_VIDEO" };
      try {
        v.muted = false;
        v.volume = 1.0;
        if (typeof seekSec === "number" && seekSec >= 0) {
          v.currentTime = seekSec;
        }
        v.playbackRate = desiredRate;
        if (v.paused) {
          await v.play().catch(() => {});
        }
      } catch (e) {
        return { ok: false, error: String(e) };
      }
      return {
        ok: true,
        paused: v.paused,
        muted: v.muted,
        volume: v.volume,
        playbackRate: v.playbackRate,
        currentTime: v.currentTime,
        duration: Number.isFinite(v.duration) ? v.duration : 0,
        readyState: v.readyState,
      };
    },
    { desiredRate: rate, seekSec },
  );
}

let st = await ensurePlayingAndRate(desiredRate, startAtSec);
// Wait for video playback to genuinely advance
const tWaitStart = Date.now();
let initialTime = st.currentTime || 0;
let started = false;
while (Date.now() - tWaitStart < 25000) {
  await page.waitForTimeout(500);
  const cur = await page.evaluate(() => {
    const v = document.querySelector("video");
    if (!v) return null;
    if (v.paused) v.play().catch(() => {});
    return {
      currentTime: v.currentTime,
      duration: Number.isFinite(v.duration) ? v.duration : 0,
      paused: v.paused,
      muted: v.muted,
      volume: v.volume,
      playbackRate: v.playbackRate,
      readyState: v.readyState,
    };
  });
  if (cur && !cur.paused && cur.currentTime > initialTime + 0.25) {
    st = cur;
    started = true;
    break;
  }
}

if (!started) {
  // Retry clicking big play toggle once more via mouse
  const box = await page.evaluate(() => {
    const el = document.querySelector(".bitmovinplayer-container") || document.querySelector("video");
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) };
  });
  if (box) {
    await page.mouse.click(box.x, box.y, { label: "retry start video playback" });
    await page.waitForTimeout(2000);
  }
  st = await ensurePlayingAndRate(desiredRate, undefined);
  if (st.paused) {
    emit({ event: "ERROR", error: "AUTOPLAY_FAILED", state: st });
    process.exit(3);
  }
}

// Re-apply playbackRate in case Bitmovin reset it during startup
await page.evaluate((r) => {
  const v = document.querySelector("video");
  if (v) {
    v.muted = false;
    v.volume = 1.0;
    v.playbackRate = r;
  }
}, desiredRate);

// Read final initial playback state + audio decode diagnostics
const startInfo = await page.evaluate(() => {
  const v = document.querySelector("video");
  return {
    currentTime: v ? v.currentTime : 0,
    duration: v && Number.isFinite(v.duration) ? v.duration : 0,
    playbackRate: v ? v.playbackRate : 1.0,
    muted: v ? v.muted : false,
    volume: v ? v.volume : 1.0,
    audioDecodedBytes: v && typeof v.webkitAudioDecodedByteCount === "number" ? v.webkitAudioDecodedByteCount : -1,
    videoDecodedBytes: v && typeof v.webkitVideoDecodedByteCount === "number" ? v.webkitVideoDecodedByteCount : -1,
  };
});
let pageInfo = null;
try {
  pageInfo = await page.info();
} catch (e) {}

const startVideoTime = startInfo.currentTime;
const wallStartMs = Date.now();
const durationSec = startInfo.duration || Number(job.durationFallbackSec || 0);

// Notify Python IMMEDIATELY so audio recording starts synchronized
emit({
  event: "PLAYBACK_STARTED",
  video_time: Number(startVideoTime.toFixed(3)),
  playback_rate: startInfo.playbackRate,
  duration_sec: Math.round(durationSec),
  muted: startInfo.muted,
  volume: startInfo.volume,
  audio_decoded_bytes: startInfo.audioDecodedBytes,
  video_decoded_bytes: startInfo.videoDecodedBytes,
  capture_screenshots: captureScreenshots,
  page_info: pageInfo,
});

// Clear/create manifest
await fs.writeFile(manifestPath, "", "utf8");

let frameIdx = 0;
let lastVideoTime = startVideoTime;
let lastProgressWallMs = Date.now();
const targetVideoStop = testSeconds > 0 ? startVideoTime + testSeconds : (durationSec > 5 ? durationSec - 3 : 0);
const maxWallSec = testSeconds > 0
  ? (testSeconds / Math.max(0.5, startInfo.playbackRate)) + 60
  : (durationSec > 0 ? (durationSec / Math.max(0.5, startInfo.playbackRate)) + 180 : 10800);

async function capturePlayerFrame(idx, vTime, wElapsed) {
  const metrics = await page.evaluate(() => {
    const el = document.querySelector(".bitmovinplayer-container") || document.querySelector("video");
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return {
      x: Math.max(0, r.left + window.scrollX),
      y: Math.max(0, r.top + window.scrollY),
      width: Math.round(r.width),
      height: Math.round(r.height),
      vw: window.innerWidth,
      vh: window.innerHeight,
    };
  });

  if (!metrics || metrics.width < 100 || metrics.height < 80) {
    return null;
  }

  // Keep player visible before capture
  await page.evaluate(() => {
    const el = document.querySelector(".bitmovinplayer-container") || document.querySelector("video");
    if (el) el.scrollIntoView({ behavior: "instant", block: "center" });
  });

  const clip = await page.evaluate(() => {
    const el = document.querySelector(".bitmovinplayer-container") || document.querySelector("video");
    const r = el.getBoundingClientRect();
    const x = Math.max(0, Math.floor(r.left));
    const y = Math.max(0, Math.floor(r.top));
    const width = Math.max(100, Math.min(Math.floor(r.width), window.innerWidth - x));
    const height = Math.max(80, Math.min(Math.floor(r.height), window.innerHeight - y));
    return { x, y, width, height, scale: 1 };
  });

  const res = await page.cdp("Page.captureScreenshot", {
    format: "png",
    clip,
    fromSurface: true,
    captureBeyondViewport: false,
  });

  const fname = `frame_${String(idx).padStart(4, "0")}.png`;
  const fpath = path.join(rawFramesDir, fname);
  await fs.writeFile(fpath, Buffer.from(res.data, "base64"));

  const rec = {
    frame_idx: idx,
    video_time_sec: Number(vTime.toFixed(2)),
    wall_elapsed_sec: Number(wElapsed.toFixed(2)),
    path: fpath.replace(/\\/g, "/"),
  };
  await fs.appendFile(manifestPath, JSON.stringify(rec) + "\n", "utf8");
  return rec;
}

// Capture frame 0 immediately
let nextCaptureWallMs = wallStartMs;
let stopReason = "completed";

while (true) {
  const nowMs = Date.now();
  const wallElapsedSec = (nowMs - wallStartMs) / 1000.0;

  const vState = await page.evaluate((r) => {
    const v = document.querySelector("video");
    if (!v) return null;
    if (Math.abs(v.playbackRate - r) > 0.02) {
      v.playbackRate = r;
    }
    return {
      currentTime: v.currentTime,
      duration: Number.isFinite(v.duration) ? v.duration : 0,
      paused: v.paused,
      ended: v.ended,
      readyState: v.readyState,
      playbackRate: v.playbackRate,
    };
  }, desiredRate);

  if (!vState) {
    stopReason = "video_element_lost";
    break;
  }

  if (vState.ended) {
    stopReason = "video_ended";
    break;
  }

  if (testSeconds > 0 && vState.currentTime >= targetVideoStop) {
    stopReason = "test_seconds_reached";
    break;
  }

  if (testSeconds === 0 && vState.duration > 10 && vState.currentTime >= vState.duration - 5) {
    stopReason = "near_end";
    break;
  }

  if (wallElapsedSec >= maxWallSec) {
    stopReason = "max_wall_timeout";
    break;
  }

  // Buffering / stall detection
  if (vState.currentTime > lastVideoTime + 0.1) {
    lastVideoTime = vState.currentTime;
    lastProgressWallMs = nowMs;
  } else {
    const stalledSec = (nowMs - lastProgressWallMs) / 1000.0;
    if (vState.paused) {
      await page.evaluate(() => {
        const v = document.querySelector("video");
        if (v && v.paused && !v.ended) v.play().catch(() => {});
      });
    }
    if (stalledSec > bufferingTimeoutSec) {
      stopReason = "buffering_timeout";
      break;
    }
  }

  if (captureScreenshots && nowMs >= nextCaptureWallMs) {
    try {
      await capturePlayerFrame(frameIdx, vState.currentTime, wallElapsedSec);
      frameIdx++;
    } catch (e) {
      const msg = String(e);
      emit({ event: "FRAME_CAPTURE_WARN", frame_idx: frameIdx, error: msg });
      if (msg.toLowerCase().includes("drm")) {
        emit({ event: "DRM_SCREENSHOT_DISABLED", reason: msg });
        break;
      }
    }
    nextCaptureWallMs = nowMs + captureIntervalSec * 1000;
  }

  await page.waitForTimeout(1000);
}

// Read final audio/video diagnostics and pause cleanly
const endState = await page.evaluate(() => {
  const v = document.querySelector("video");
  const cur = v ? v.currentTime : 0;
  const dur = v && Number.isFinite(v.duration) ? v.duration : 0;
  const rate = v ? v.playbackRate : 1.0;
  const audioBytes = v && typeof v.webkitAudioDecodedByteCount === "number" ? v.webkitAudioDecodedByteCount : -1;
  const videoBytes = v && typeof v.webkitVideoDecodedByteCount === "number" ? v.webkitVideoDecodedByteCount : -1;
  const muted = v ? v.muted : false;
  const volume = v ? v.volume : 0;
  if (v) v.pause();
  return { currentTime: cur, duration: dur, playbackRate: rate, audioBytes, videoBytes, muted, volume };
});

if (captureScreenshots) {
  try {
    await capturePlayerFrame(frameIdx, endState.currentTime, (Date.now() - wallStartMs) / 1000.0);
    frameIdx++;
  } catch (e) {
    // Ignore final frame error
  }
}

emit({
  event: "CAPTURE_DONE",
  stop_reason: stopReason,
  start_video_time_sec: Number(startVideoTime.toFixed(3)),
  end_video_time_sec: Number(endState.currentTime.toFixed(3)),
  captured_video_sec: Number((endState.currentTime - startVideoTime).toFixed(3)),
  wall_elapsed_sec: Number(((Date.now() - wallStartMs) / 1000.0).toFixed(2)),
  actual_playback_rate: endState.playbackRate,
  audio_decoded_bytes: endState.audioBytes,
  video_decoded_bytes: endState.videoBytes,
  muted: endState.muted,
  volume: endState.volume,
  frames_captured: frameIdx,
  duration_sec: Math.round(endState.duration || durationSec),
});
