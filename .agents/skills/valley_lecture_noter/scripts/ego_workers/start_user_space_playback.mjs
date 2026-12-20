// Open a NEW temporary tab inside user-owned Space 0, start lecture playback at the desired rate,
// then immediately finish({ keep: [tempTabLabel] }) so Space 0 returns to user ownership (UNMUTED!).
// NEVER touches or closes any existing user tab.

const fs = await import("node:fs/promises");

const jobFile = globalThis.__VLN_JOB_FILE;
if (!jobFile) {
  console.error(JSON.stringify({ ok: false, error: "Missing globalThis.__VLN_JOB_FILE" }));
  process.exit(1);
}

const job = JSON.parse(await fs.readFile(jobFile, "utf8"));
const targetUrl = job.url;
const desiredRate = Number(job.playbackRate || 1.0);
const startAtSec = Number(job.startAtSec || 0);
const reuseUserTab = job.reuseUserTab !== false; // default true to avoid newPage() auto-mute

const spaces = await listTaskSpaces();
// Prefer Space 0 if user-owned, otherwise first user-owned space
let targetSpace = spaces.find((s) => s.id === 0 && s.ownership === "user")
  || spaces.find((s) => s.ownership === "user")
  || spaces.find((s) => s.id === 0);

if (!targetSpace) {
  const errRes = { ok: false, error: "NO_USER_SPACE_FOUND" };
  await fs.writeFile(job.outFile, JSON.stringify(errRes, null, 2), "utf8");
  console.log(JSON.stringify(errRes));
  process.exit(3);
}

const task = targetSpace.ownership === "user"
  ? await claimTaskSpace(targetSpace.id)
  : targetSpace.ownership === "agentDelegatedToUser"
    ? await takeOverTaskSpace(targetSpace.id)
    : await useTaskSpace(targetSpace.id);

let page = null;
let originalUrl = null;
let usedExistingUserTab = false;
try {
  if (reuseUserTab) {
    const tabs = await task.tabs();
    const userTab =
      tabs.find((t) => t.openedBy === "unknown" && (t.url || "").includes("valley.town")) ||
      tabs.find((t) => t.openedBy === "unknown") ||
      tabs[0];
    if (userTab && userTab.label) {
      page = task.page(userTab.label);
      originalUrl = userTab.url || null;
      usedExistingUserTab = true;
    }
  }
  if (!page) {
    page = await task.newPage();
  }
  const tempLabel = page.label;
  const currentTabUrl = await page.url().catch(() => "");
  if (!currentTabUrl || currentTabUrl.split("?")[0] !== targetUrl.split("?")[0]) {
    await page.goto(targetUrl);
  }

  await page.waitForFunction(
    () => document.body && document.body.innerText.trim().length > 20,
    undefined,
    { timeout: 15000 },
  ).catch(() => {});

  if ((await page.url()).includes("/login")) {
    const authRes = { ok: false, error: "AUTH_REQUIRED", url: await page.url() };
    await fs.writeFile(job.outFile, JSON.stringify(authRes, null, 2), "utf8");
    await task.finish({ keep: [] });
    console.log(JSON.stringify(authRes));
    process.exit(2);
  }

  await page.waitForFunction(
    () => Boolean(document.querySelector(".bitmovinplayer-container") || document.querySelector("video")),
    undefined,
    { timeout: 25000 },
  );

  // Wait for video element to appear and scroll into view
  await page.evaluate(() => {
    const el = document.querySelector(".bitmovinplayer-container") || document.querySelector("video");
    if (el) el.scrollIntoView({ behavior: "instant", block: "center" });
  });
  await page.waitForTimeout(800);

  // Use real mouse click on Bitmovin container center (genuine user gesture satisfies autoplay policy)
  const box = await page.evaluate(() => {
    const el = document.querySelector(".bitmovinplayer-container") || document.querySelector("video");
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) };
  });
  if (box) {
    await page.mouse.click(box.x, box.y, { label: "start lecture playback" });
  }

  // Wait for video metadata / manifest to load
  await page.waitForFunction(
    () => {
      const v = document.querySelector("video");
      return v && v.readyState >= 1 && Number.isFinite(v.duration) && v.duration > 0;
    },
    undefined,
    { timeout: 20000 },
  ).catch(() => {});

  // Unmute, set volume=1.0, play, and seek if requested
  const initial = await page.evaluate(
    async ({ rate, seekSec }) => {
      const v = document.querySelector("video");
      if (!v) return { ok: false, error: "NO_VIDEO" };
      v.muted = false;
      v.volume = 1.0;
      v.playbackRate = rate;
      if (v.paused) {
        await v.play().catch(() => {});
      }
      if (seekSec > 0) {
        await new Promise((resolve) => {
          const timer = setTimeout(resolve, 6000);
          v.addEventListener("seeked", () => {
            clearTimeout(timer);
            resolve();
          }, { once: true });
          v.currentTime = seekSec;
        });
        if (v.paused) await v.play().catch(() => {});
      }
      return {
        ok: true,
        currentTime: v.currentTime,
        duration: Number.isFinite(v.duration) ? v.duration : 0,
        paused: v.paused,
        readyState: v.readyState,
      };
    },
    { rate: desiredRate, seekSec: startAtSec },
  );

  // Wait for playback to genuinely advance
  const t0 = Date.now();
  let startTime = initial.currentTime || 0;
  let lastSt = initial;
  let playing = false;
  while (Date.now() - t0 < 25000) {
    await page.waitForTimeout(500);
    const st = await page.evaluate((r) => {
      const v = document.querySelector("video");
      if (!v) return null;
      if (v.paused) v.play().catch(() => {});
      if (Math.abs(v.playbackRate - r) > 0.02) v.playbackRate = r;
      v.muted = false;
      v.volume = 1.0;
      return {
        currentTime: v.currentTime,
        duration: Number.isFinite(v.duration) ? v.duration : 0,
        paused: v.paused,
        readyState: v.readyState,
        playbackRate: v.playbackRate,
        muted: v.muted,
        volume: v.volume,
        audioDecodedBytes: typeof v.webkitAudioDecodedByteCount === "number" ? v.webkitAudioDecodedByteCount : -1,
      };
    }, desiredRate);
    lastSt = st;

    if (st && !st.paused && st.currentTime > startTime + 0.25) {
      playing = true;
      const result = {
        ok: true,
        spaceId: targetSpace.id,
        tempTabLabel: tempLabel,
        usedExistingUserTab,
        originalUrl,
        start_video_time_sec: Number(st.currentTime.toFixed(3)),
        duration_sec: Math.round(st.duration || 0),
        actual_playback_rate: st.playbackRate,
        muted: st.muted,
        volume: st.volume,
        audio_decoded_bytes: st.audioDecodedBytes,
      };
      await fs.writeFile(job.outFile, JSON.stringify(result, null, 2), "utf8");
      // Release Space 0 back to user ownership; user tabs stay open even with keep: []
      await task.finish({ keep: usedExistingUserTab ? [] : [tempLabel] });
      console.log(JSON.stringify(result));
      break;
    }
  }

  if (!playing) {
    const failRes = { ok: false, error: "AUTOPLAY_FAILED", spaceId: targetSpace.id, lastState: lastSt, initial };
    await fs.writeFile(job.outFile, JSON.stringify(failRes, null, 2), "utf8");
    await task.finish({ keep: [] });
    console.log(JSON.stringify(failRes));
    process.exit(4);
  }
} catch (err) {
  const errRes = { ok: false, error: String(err) };
  await fs.writeFile(job.outFile, JSON.stringify(errRes, null, 2), "utf8").catch(() => {});
  try {
    await task.finish({ keep: [] });
  } catch (e) {}
  console.log(JSON.stringify(errRes));
  process.exit(5);
}
