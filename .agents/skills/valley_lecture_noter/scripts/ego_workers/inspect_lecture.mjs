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
const specialDetailRegex = /\/neuron-club\/special-lectures\/([^/?#]+)/i;
const trainingDetailRegex = /\/training\/([^/?#]+)\/lecture\/([^/?#]+)/i;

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

// If we landed on a list/catalog page and pickLatest is requested, pick the first lecture detail link
const curPathname = new URL(curUrl).pathname;
const isDetail = specialDetailRegex.test(curPathname) || trainingDetailRegex.test(curPathname);
let availableLectures = [];
if (!isDetail) {
  await page.waitForTimeout(2000);
  availableLectures = await page.evaluate(() => {
    const specialRe = /\/neuron-club\/special-lectures\/([^/?#]+)/i;
    const trainingLecRe = /\/training\/([^/?#]+)\/lecture\/([^/?#]+)/i;
    const trainingProgRe = /\/training\/([^/?#]+)\/?$/i;

    const seen = new Set();
    const detailItems = [];
    const programItems = [];

    const anchors = [...document.querySelectorAll('a[href*="/neuron-club/special-lectures/"], a[href*="/training/"]')];
    for (const a of anchors) {
      const href = a.href;
      if (!href || seen.has(href)) continue;
      let pathname = "";
      try {
        pathname = new URL(href).pathname;
      } catch (e) {
        continue;
      }
      const text = (a.innerText || "").replace(/\s+/g, " ").trim().slice(0, 200);
      const tMatch = pathname.match(trainingLecRe);
      if (tMatch) {
        seen.add(href);
        detailItems.push({
          lectureType: "training",
          programSlug: tMatch[1],
          lectureId: tMatch[2],
          url: href,
          text,
        });
        continue;
      }
      const sMatch = pathname.match(specialRe);
      if (sMatch) {
        seen.add(href);
        detailItems.push({
          lectureType: "special_lecture",
          programSlug: null,
          lectureId: sMatch[1],
          url: href,
          text,
        });
        continue;
      }
      const pMatch = pathname.match(trainingProgRe);
      if (pMatch && pMatch[1] !== "lecture") {
        seen.add(href);
        programItems.push({
          lectureType: "training_program",
          programSlug: pMatch[1],
          lectureId: pMatch[1],
          url: href,
          text,
        });
      }
    }
    return detailItems.length > 0 ? detailItems : programItems;
  });

  if (job.pickLatest && availableLectures.length > 0 && availableLectures[0].lectureType !== "training_program") {
    targetUrl = availableLectures[0].url;
    await page.goto(targetUrl);
    await page.waitForFunction(
      () => document.body && document.body.innerText.trim().length > 20,
      undefined,
      { timeout: 15000 },
    ).catch(() => {});
  } else {
    const sliced = availableLectures.slice(0, 20);
    const listResult = {
      ok: false,
      error: "LIST_PAGE_ONLY",
      url: curUrl,
      available_lectures: sliced,
      availableLectures: sliced,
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
  const pathname = location.pathname;
  const tMatch = pathname.match(/\/training\/([^/?#]+)\/lecture\/([^/?#]+)/i);
  const sMatch = pathname.match(/\/neuron-club\/special-lectures\/([^/?#]+)/i);

  const lectureType = tMatch ? "training" : "special_lecture";
  const programSlug = tMatch ? tMatch[1] : "";
  const lectureId = tMatch ? tMatch[2] : (sMatch ? sMatch[1] : "");

  // Extract heading/title (avoid sidebar nav labels and Training UI chrome)
  const navBlacklist = /^(더 많은 서비스|즐겨찾기|알려드립니다|댓글|BackReset|Neuron Club|연사특강 시리즈의 다른글|강의 시청에서 무엇이 궁금하세요|강의 평가|CereFin|아카데미|투자 교육|종료|목록 보기|자동재생|영상 소개|보충 설명)/;
  const hCandidates = [...document.querySelectorAll("main h1, main h2, article h1, article h2, h1, h2")]
    .map((el) => (el.innerText || "").replace(/\s+/g, " ").trim())
    .filter((t) => t.length >= 4 && t.length <= 240 && !navBlacklist.test(t));

  const bodyText = (document.body.innerText || "").slice(0, 5000);
  const bodyLines = bodyText.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  const pageTitle = document.title || "";

  let title = "";
  let courseTitle = "";
  let lectureTitle = "";
  let description = "";
  let supplement = "";
  let refDate = "";
  let speaker = "";

  if (lectureType === "training") {
    const h3Candidates = [...document.querySelectorAll("main h3, article h3, h3")]
      .map((el) => (el.innerText || "").replace(/\s+/g, " ").trim())
      .filter((t) => t.length >= 2 && t.length <= 200 && !navBlacklist.test(t));

    courseTitle = h3Candidates[0] || programSlug || "";
    lectureTitle = hCandidates[0] || pageTitle.replace(/\s*\|\s*Valley AI.*$/i, "").trim();

    if (courseTitle && lectureTitle && !lectureTitle.includes(courseTitle)) {
      title = `${courseTitle} — ${lectureTitle}`;
    } else {
      title = lectureTitle || courseTitle || pageTitle.replace(/\s*\|\s*Valley AI.*$/i, "").trim();
    }

    // Extract description between "영상 소개" and ("보충 설명" | "강의 평가" | "CereFin")
    const descMatch = bodyText.match(/영상\s*소개\s*\r?\n([\s\S]*?)(?=\r?\n\s*(?:보충\s*설명|강의\s*평가|CereFin)|$)/);
    if (descMatch) {
      description = descMatch[1].trim().slice(0, 2000);
    }

    // Extract supplement / chapter timestamps between "보충 설명" and ("강의 평가" | "CereFin")
    const suppMatch = bodyText.match(/보충\s*설명\s*\r?\n([\s\S]*?)(?=\r?\n\s*(?:강의\s*평가|CereFin)|$)/);
    if (suppMatch) {
      supplement = suppMatch[1].trim().slice(0, 3000);
    }

    // Explicit date if present in title/courseTitle/description
    const dateMatch =
      title.match(/\[(20\d{2})[.\-/](\d{1,2})[.\-/](\d{1,2})\]/) ||
      description.match(/(20\d{2})[.\-/년\s]+(0?[1-9]|1[0-2])[.\-/월\s]+(0?[1-9]|[12]\d|3[01])/);
    if (dateMatch) {
      refDate = `${dateMatch[1]}-${String(dateMatch[2]).padStart(2, "0")}-${String(dateMatch[3]).padStart(2, "0")}`;
    }

    // Speaker heuristic for Training courses
    const bodySpeakerMatch = bodyText.match(/(?:연사|강사)\s*[:：]\s*([^\r\n]{2,40})/);
    const roleMatch = `${courseTitle} ${lectureTitle}`.match(/([가-힣]{2,4}\s*(?:회계사|교수|대표|박사|애널리스트|연구위원|연구원|위원|부부장|작가|기자|팀장|이사|변호사|세무사|전문가|본부장|센터장))/);
    const genericPrefixRe = /^(세계|투자|실전|근거|매크로|주식|시장|경제|가치|기초|입문|기본|심화|한국|미국|글로벌|우리|오늘|내일)$/;
    const possessiveMatch = courseTitle.match(/^([가-힣A-Za-z0-9]{2,12})의\s+/);

    if (bodySpeakerMatch) {
      speaker = bodySpeakerMatch[1].trim();
    } else if (roleMatch) {
      speaker = roleMatch[1].trim();
    } else if (possessiveMatch && !genericPrefixRe.test(possessiveMatch[1])) {
      speaker = possessiveMatch[1].trim();
    }
  } else {
    const lectureLine = bodyLines.find((l) => /^\[\d{4}\.\d{2}\.\d{2}\]\s*(?:연사특강|특강)/.test(l) && !/영상입니다/.test(l));
    const topicLine = bodyLines.find((l) => /^주제\s*[:：]\s*/.test(l));
    title =
      hCandidates.find((t) => /연사특강|특강|\[\d{4}\.\d{2}\.\d{2}\]/.test(t)) ||
      hCandidates.find((t) => t.includes("|")) ||
      lectureLine ||
      (topicLine ? topicLine.replace(/^주제\s*[:：]\s*/, "").trim() : "") ||
      hCandidates[0] ||
      pageTitle.replace(/\s*\|\s*Valley AI.*$/i, "").trim();
    lectureTitle = title;

    // Gather visible text for date/speaker/duration fallback
    const dateMatch =
      title.match(/\[(20\d{2})[.\-/](\d{1,2})[.\-/](\d{1,2})\]/) ||
      bodyText.match(/(20\d{2})[.\-/년\s]+(0?[1-9]|1[0-2])[.\-/월\s]+(0?[1-9]|[12]\d|3[01])/);
    if (dateMatch) {
      refDate = `${dateMatch[1]}-${String(dateMatch[2]).padStart(2, "0")}-${String(dateMatch[3]).padStart(2, "0")}`;
    }

    // Speaker heuristic: body "연사: ..." > title role pattern > title bracket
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
  }

  // Video & Bitmovin diagnostics
  const video = document.querySelector("video");
  const container = document.querySelector(".bitmovinplayer-container") || video;
  const durEl = document.querySelector(".bmpui-label-metadata-duration");
  let durText = durEl ? (durEl.innerText || "").trim() : "";
  if (!/^\d{1,2}:\d{2}(:\d{2})?$/.test(durText) || durText === "00:00:00" || durText === "00:00") {
    const hmsMatches = bodyText.match(/\b(\d{2}:\d{2}:\d{2})\b/g) || [];
    durText = hmsMatches.find((t) => t !== "00:00:00") || "";
    if (!durText && lectureTitle) {
      const idx = bodyLines.indexOf(lectureTitle);
      if (idx >= 0 && idx + 1 < bodyLines.length && /^\d{1,2}:\d{2}$/.test(bodyLines[idx + 1])) {
        durText = bodyLines[idx + 1];
      }
    }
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
    lecture_type: lectureType,
    program_slug: programSlug,
    lecture_id: lectureId,
    source_url: url,
    title,
    course_title: courseTitle,
    lecture_title: lectureTitle,
    description,
    supplement,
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
console.log(JSON.stringify({ ok: true, lecture_type: meta.lecture_type, program_slug: meta.program_slug, lecture_id: meta.lecture_id, title: meta.title, speaker: meta.speaker, duration_sec: meta.duration_sec, has_bitmovin: meta.has_bitmovin_container }));
