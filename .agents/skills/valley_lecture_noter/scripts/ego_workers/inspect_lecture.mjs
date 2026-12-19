// Open or reuse the isolated valley-lecture-noter TaskSpace and inspect lecture metadata.

const fs = await import("node:fs/promises");

const jobFile = globalThis.__VLN_JOB_FILE;
if (!jobFile) {
  console.error(JSON.stringify({ ok: false, error: "Missing globalThis.__VLN_JOB_FILE" }));
  process.exit(1);
}

const job = JSON.parse(await fs.readFile(jobFile, "utf8"));
const spaceName = job.taskSpaceName || "valley-lecture-noter";
const listUrl = job.listUrl || "https://www.valley.town/neuron-club/special-lectures";
const detailRegex = /\/neuron-club\/special-lectures\/([^/?#]+)/i;

async function acquireSpace(name) {
  const entry = (await listTaskSpaces()).find((s) => s.name === name);
  if (!entry) return await createTaskSpace(name);
  if (entry.ownership === "user") return await claimTaskSpace(name);
  if (entry.ownership === "agentDelegatedToUser") return await takeOverTaskSpace(name);
  return await useTaskSpace(name);
}

const task = await acquireSpace(spaceName);
const page = task.page("p1");

let targetUrl = job.url || listUrl;
await page.goto(targetUrl);

// Wait briefly for SPA hydration
await page.waitForFunction(
  () => document.body && document.body.innerText.trim().length > 20,
  undefined,
  { timeout: 15000 },
).catch(() => {});

const curUrl = await page.url();
if (curUrl.includes("/login")) {
  const authResult = { ok: false, error: "AUTH_REQUIRED", url: curUrl };
  await fs.writeFile(job.outFile, JSON.stringify(authResult, null, 2), "utf8");
  console.log(JSON.stringify(authResult));
  process.exit(2);
}

// If we landed on the list page and pickLatest is requested (or no specific lecture URL was given), pick the first lecture detail link
const isDetail = detailRegex.test(new URL(curUrl).pathname);
let availableLectures = [];
if (!isDetail) {
  await page.waitForTimeout(2000);
  availableLectures = await page.evaluate(() => {
    const anchors = [...document.querySelectorAll('a[href*="/neuron-club/special-lectures/"]')];
    const seen = new Set();
    const items = [];
    for (const a of anchors) {
      const href = a.href;
      const m = href.match(/\/neuron-club\/special-lectures\/([^/?#]+)/i);
      if (!m || seen.has(href)) continue;
      seen.add(href);
      items.push({
        lectureId: m[1],
        url: href,
        text: (a.innerText || "").replace(/\s+/g, " ").trim().slice(0, 200),
      });
    }
    return items;
  });

  if (job.pickLatest && availableLectures.length > 0) {
    targetUrl = availableLectures[0].url;
    await page.goto(targetUrl);
    await page.waitForFunction(
      () => document.body && document.body.innerText.trim().length > 20,
      undefined,
      { timeout: 15000 },
    ).catch(() => {});
  } else {
    const listResult = {
      ok: false,
      error: "LIST_PAGE_ONLY",
      url: curUrl,
      availableLectures: availableLectures.slice(0, 10),
    };
    await fs.writeFile(job.outFile, JSON.stringify(listResult, null, 2), "utf8");
    console.log(JSON.stringify(listResult));
    process.exit(4);
  }
}

// Wait for video element or Bitmovin container to load metadata
await page.waitForFunction(
  () => {
    const v = document.querySelector("video");
    const c = document.querySelector(".bitmovinplayer-container");
    return Boolean(c || v);
  },
  undefined,
  { timeout: 20000 },
).catch(() => {});

// Allow Bitmovin manifest to populate duration if possible
await page.waitForFunction(
  () => {
    const v = document.querySelector("video");
    return v && Number.isFinite(v.duration) && v.duration > 0;
  },
  undefined,
  { timeout: 15000 },
).catch(() => {});

await page.waitForTimeout(1000);

const meta = await page.evaluate(() => {
  const url = location.href;
  const m = location.pathname.match(/\/neuron-club\/special-lectures\/([^/?#]+)/i);
  const lectureId = m ? m[1] : "";

  // Extract heading/title (avoid sidebar nav labels like "더 많은 서비스")
  const navBlacklist = /^(더 많은 서비스|즐겨찾기|알려드립니다|댓글|BackReset|Neuron Club|연사특강 시리즈의 다른글)/;
  const hCandidates = [...document.querySelectorAll("main h1, main h2, article h1, article h2, h1, h2")]
    .map((el) => (el.innerText || "").replace(/\s+/g, " ").trim())
    .filter((t) => t.length >= 6 && t.length <= 240 && !navBlacklist.test(t));

  const pageTitle = document.title || "";
  let title =
    hCandidates.find((t) => /연사특강|특강|\[\d{4}\.\d{2}\.\d{2}\]/.test(t)) ||
    hCandidates.find((t) => t.includes("|")) ||
    hCandidates[0] ||
    pageTitle.replace(/\s*\|\s*Valley AI.*$/i, "").trim();

  // Gather visible text for date/speaker/duration fallback
  const bodyText = (document.body.innerText || "").slice(0, 4000);
  const dateMatch =
    title.match(/\[(20\d{2})[.\-/](\d{1,2})[.\-/](\d{1,2})\]/) ||
    bodyText.match(/(20\d{2})[.\-/년\s]+(0?[1-9]|1[0-2])[.\-/월\s]+(0?[1-9]|[12]\d|3[01])/);
  let refDate = "";
  if (dateMatch) {
    refDate = `${dateMatch[1]}-${String(dateMatch[2]).padStart(2, "0")}-${String(dateMatch[3]).padStart(2, "0")}`;
  }

  // Speaker heuristic: body "연사: ..." > title role pattern > title bracket
  let speaker = "";
  const bodySpeakerMatch = bodyText.match(/연사\s*[:：]\s*([^\r\n]{2,40})/);
  const roleMatch = title.match(/([가-힣]{2,4}\s*(?:회계사|교수|대표|박사|애널리스트|연구위원|연구원|위원|부부장|작가|기자|팀장|이사|변호사|세무사|전문가|본부장|센터장))/);
  if (bodySpeakerMatch) {
    speaker = bodySpeakerMatch[1].trim();
  } else if (roleMatch) {
    speaker = roleMatch[1].trim();
  } else {
    const bracketMatch = title.match(/^\[([^\]]{2,20})\]/);
    if (bracketMatch && !/특강|연사|라이브|다시보기|\d{4}/.test(bracketMatch[1])) {
      speaker = bracketMatch[1].trim();
    }
  }

  // Video & Bitmovin diagnostics
  const video = document.querySelector("video");
  const container = document.querySelector(".bitmovinplayer-container") || video;
  const durEl = document.querySelector(".bmpui-label-metadata-duration");
  let durText = durEl ? (durEl.innerText || "").trim() : "";
  if (!/^\d{1,2}:\d{2}(:\d{2})?$/.test(durText)) {
    const tMatch = bodyText.match(/\b(\d{2}:\d{2}:\d{2})\b/);
    durText = tMatch ? tMatch[1] : "";
  }

  let durationSec = 0;
  if (video && Number.isFinite(video.duration) && video.duration > 0) {
    durationSec = Math.round(video.duration);
  } else if (durText) {
    const parts = durText.match(/(\d+):(\d+)(?::(\d+))?/);
    if (parts) {
      if (parts[3] !== undefined) {
        durationSec = Number(parts[1]) * 3600 + Number(parts[2]) * 60 + Number(parts[3]);
      } else {
        durationSec = Number(parts[1]) * 60 + Number(parts[2]);
      }
    }
  }

  const rect = container ? container.getBoundingClientRect() : null;

  return {
    ok: true,
    lecture_id: lectureId,
    source_url: url,
    title,
    page_title: pageTitle,
    speaker,
    ref_date: refDate,
    duration_sec: durationSec,
    duration_text: durText,
    has_video: Boolean(video),
    has_bitmovin_container: Boolean(document.querySelector(".bitmovinplayer-container")),
    video_ready_state: video ? video.readyState : -1,
    video_width: video ? video.videoWidth : 0,
    video_height: video ? video.videoHeight : 0,
    player_rect: rect
      ? { x: Math.round(rect.x), y: Math.round(rect.y), width: Math.round(rect.width), height: Math.round(rect.height) }
      : null,
    h_candidates: hCandidates.slice(0, 5),
    body_excerpt: bodyText.slice(0, 600),
    available_lectures_sample: [],
  };
});

await fs.writeFile(job.outFile, JSON.stringify(meta, null, 2), "utf8");
console.log(JSON.stringify({ ok: true, lecture_id: meta.lecture_id, title: meta.title, duration_sec: meta.duration_sec, has_bitmovin: meta.has_bitmovin_container }));
