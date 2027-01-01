// docs/data/jobs.json을 로드해 필터링, 상세 모달, localStorage 메모 관리 및 JSON 백업/복원을 처리한다.

const STORAGE_KEY = "infra_radar_user_notes_v1";

const TIER_LABELS = {
  IDC: "IDC / 데이터센터",
  HOSPITAL: "대학·대형병원",
  RND_UTILITY: "R&D / 유틸리티",
  LARGE_OFFICE: "대형빌딩",
  UNKNOWN: "미분류",
};

const LOCATION_LABELS = {
  1: "1권역",
  2: "2권역",
  3: "3권역",
  0: "기타 권역",
};

const BUCKET_META = {
  tier1_cs_idc: { label: "1군 CS·IDC", cls: "bg-blue-50 text-blue-700 border-blue-200" },
  stretch_oem_bms: { label: "상향 OEM·BMS", cls: "bg-violet-50 text-violet-700 border-violet-200" },
  safety_fm: { label: "안전망 FM", cls: "bg-emerald-50 text-emerald-700 border-emerald-200" },
  backup_knowledgesic: { label: "백업 지산", cls: "bg-slate-100 text-slate-600 border-slate-200" },
};

const SHIFT_TIER_META = {
  preferred: { label: "선호 교대", cls: "bg-emerald-50 text-emerald-700 border-emerald-200" },
  bridge: { label: "징검다리 교대", cls: "bg-amber-50 text-amber-800 border-amber-300" },
  avoid_flag: { label: "비선호 교대", cls: "bg-rose-50 text-rose-700 border-rose-200" },
};

const BARRIER_LABELS = {
  major_req: "전공필수",
  business_english: "비즈니스 영어",
  senior_preferred: "경력우대",
  license_gap: "자격허들",
  low_wage_shift: "교대 저임금",
};

const EMPLOYMENT_RISK_LABELS = {
  regular: "정규직",
  contract_or_subcontract: "계약/도급",
  unknown: "미확인",
};

const BREAKDOWN_META = [
  { key: "facility", label: "현장 티어·규모", max: 35, min: 0 },
  { key: "equipment", label: "기계·공조 설비", max: 25, min: -20 },
  { key: "entry_fit", label: "신입·자격 적합성", max: 20, min: -55 },
  { key: "shift", label: "근무 형태", max: 10, min: 0 },
  { key: "location", label: "출퇴근 접근성", max: 10, min: 0 },
  { key: "penalty", label: "리스크 감점", max: 0, min: -45 },
];

const TRACK_META = {
  MFG_UTILITY: { label: "제조 유틸리티", cls: "bg-teal-50 text-teal-800 border-teal-200" },
  MEP_OM: { label: "MEP O&M", cls: "bg-indigo-50 text-indigo-800 border-indigo-200" },
  FM_BRIDGE: { label: "대형 FM", cls: "bg-emerald-50 text-emerald-700 border-emerald-200" },
  IDC_CRITICAL: { label: "IDC", cls: "bg-sky-50 text-sky-800 border-sky-200" },
};

const state = {
  data: null,
  activeTab: "open",
  activeTrack: "",
  selectedJob: null,
  notes: loadNotes(),
};

function loadNotes() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

function saveNotes() {
  localStorage.setItem(STORAGE_KEY, JSON.stringify(state.notes));
}

function getJobNote(jobId) {
  const entry = state.notes[jobId];
  return {
    status: entry?.status || "미검토",
    memo: entry?.memo || "",
    updated_at: entry?.updated_at || "",
  };
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function formatDate(iso) {
  if (!iso) return "-";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  const yyyy = d.getFullYear();
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  return `${yyyy}-${mm}-${dd}`;
}

function formatDateTime(iso) {
  if (!iso) return "기록 없음";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return d.toLocaleString("ko-KR", { hour12: false });
}

function showBanner(message, tone = "info") {
  const el = document.getElementById("status-banner");
  const palette = {
    info: "bg-blue-50 border-blue-200 text-blue-800",
    success: "bg-emerald-50 border-emerald-200 text-emerald-800",
    error: "bg-rose-50 border-rose-200 text-rose-800",
  };
  el.className = `rounded-lg px-4 py-2.5 text-sm border ${palette[tone] || palette.info}`;
  el.textContent = message;
  el.classList.remove("hidden");
  window.clearTimeout(showBanner._timer);
  showBanner._timer = window.setTimeout(() => el.classList.add("hidden"), 4000);
}

function getFilteredJobs() {
  if (!state.data) return [];
  const baseList = state.activeTab === "open" ? state.data.open_jobs : state.data.closed_jobs;
  const search = document.getElementById("filter-search").value.trim().toLowerCase();
  const tier = document.getElementById("filter-tier").value;
  const shift = document.getElementById("filter-shift").value;
  const location = document.getElementById("filter-location").value;
  const myStatus = document.getElementById("filter-my-status").value;
  const entryOnly = document.getElementById("filter-entry-only").checked;
  const includeBridge = document.getElementById("filter-include-bridge").checked;
  const bucket = document.getElementById("filter-bucket").value;
  const stretchMode = document.getElementById("filter-stretch-mode").value;
  const minScore = Number(document.getElementById("filter-min-score").value || 0);

  return baseList.filter((job) => {
    const a = job.llm_analysis || {};
    const note = getJobNote(job.id);
    const jobBucket = job.entry_bucket || a.entry_bucket || "safety_fm";
    const jobShiftTier = job.shift_tier || a.shift_tier || "preferred";
    const jobTrack = job.track || a.track || "FM_BRIDGE";
    const barriers = job.barrier_flags || a.barrier_flags || [];
    const isStretch =
      jobBucket === "stretch_oem_bms" ||
      barriers.includes("major_req") ||
      barriers.includes("business_english");

    if (state.activeTrack && jobTrack !== state.activeTrack) return false;
    if (tier && a.facility_tier !== tier) return false;
    if (shift && (a.shift_type || job.work_type) !== shift) return false;
    if (location && String(job.location_tier) !== location) return false;
    if (myStatus && note.status !== myStatus) return false;
    if (entryOnly && !a.entry_level_ok) return false;
    if (!includeBridge && jobShiftTier === "bridge") return false;
    if (bucket && jobBucket !== bucket) return false;
    if (stretchMode === "only" && !isStretch) return false;
    if (stretchMode === "exclude" && isStretch) return false;
    if (minScore && Number(job.total_score || 0) < minScore) return false;

    if (search) {
      const hay = [
        job.company_name,
        job.title,
        job.work_address,
        a.one_line_summary,
        ...(a.key_equipments || []),
        ...(a.preferred_certs || []),
      ]
        .join(" ")
        .toLowerCase();
      if (!hay.includes(search)) return false;
    }
    return true;
  });
}

function renderSummary() {
  const s = state.data?.summary || {};
  document.getElementById("stat-open-count").textContent = String(s.open_count ?? 0);
  document.getElementById("stat-recommended-count").textContent = String(s.recommended_count ?? 0);
  document.getElementById("stat-closed-count").textContent = String(s.closed_count ?? 0);
  document.getElementById("stat-last-crawled").textContent = formatDateTime(state.data?.last_crawled_at);
  document.getElementById("tab-open-badge").textContent = String(s.open_count ?? 0);
  document.getElementById("tab-closed-badge").textContent = String(s.closed_count ?? 0);
}

function statusBadgeColor(status) {
  switch (status) {
    case "관심":
      return "bg-indigo-50 text-indigo-700 border-indigo-200";
    case "지원완료":
      return "bg-emerald-50 text-emerald-700 border-emerald-200";
    case "면접":
      return "bg-blue-50 text-blue-700 border-blue-200";
    case "서류탈락":
      return "bg-rose-50 text-rose-700 border-rose-200";
    case "보류":
      return "bg-amber-50 text-amber-700 border-amber-200";
    default:
      return "bg-slate-50 text-slate-600 border-slate-200";
  }
}

function renderTrackCounts() {
  const baseList = state.data
    ? state.activeTab === "open"
      ? state.data.open_jobs
      : state.data.closed_jobs
    : [];
  const counts = { "": baseList.length, MFG_UTILITY: 0, MEP_OM: 0, FM_BRIDGE: 0, IDC_CRITICAL: 0 };
  baseList.forEach((j) => {
    const t = j.track || j.llm_analysis?.track || "FM_BRIDGE";
    if (t in counts) counts[t] += 1;
  });
  document.querySelectorAll("[data-track-count]").forEach((el) => {
    const key = el.getAttribute("data-track-count") || "";
    el.textContent = String(counts[key] ?? 0);
  });
}

function renderJobs() {
  renderTrackCounts();
  const container = document.getElementById("jobs-container");
  const empty = document.getElementById("empty-state");
  const filtered = getFilteredJobs();

  document.getElementById("result-count-label").textContent = `표시 중: ${filtered.length}건`;

  if (filtered.length === 0) {
    container.innerHTML = "";
    empty.classList.remove("hidden");
    return;
  }

  empty.classList.add("hidden");
  container.innerHTML = filtered
    .map((job) => {
      const a = job.llm_analysis || {};
      const note = getJobNote(job.id);
      const repostCount = job.series?.repost_count || 0;
      const tierLabel = TIER_LABELS[a.facility_tier] || "미분류";
      const locLabel = LOCATION_LABELS[job.location_tier] || "기타 권역";
      const scoreClass = job.total_score >= 80 ? "bg-blue-600 text-white" : "bg-slate-800 text-white";
      const equipments = (a.key_equipments || []).slice(0, 4);
      const handsOn = (job.hands_on_systems && job.hands_on_systems.length > 0)
        ? job.hands_on_systems.slice(0, 5)
        : (a.hands_on_systems && a.hands_on_systems.length > 0)
          ? a.hands_on_systems.slice(0, 5)
          : equipments;
      const jobTrack = job.track || a.track || "FM_BRIDGE";
      const trackMeta = TRACK_META[jobTrack] || TRACK_META.FM_BRIDGE;
      const redFlags = (job.red_flags && job.red_flags.length > 0)
        ? job.red_flags.slice(0, 2)
        : (a.red_flags || []).slice(0, 2);
      const jobBucket = job.entry_bucket || a.entry_bucket || "safety_fm";
      const bucketMeta = BUCKET_META[jobBucket] || BUCKET_META.safety_fm;
      const jobShiftTier = job.shift_tier || a.shift_tier || "preferred";
      const shiftTierMeta = SHIFT_TIER_META[jobShiftTier] || SHIFT_TIER_META.preferred;
      const proofKeywords = (job.career_proof_keywords || a.career_proof_keywords || []).slice(0, 4);
      const barrierFlags = (job.barrier_flags || a.barrier_flags || []).slice(0, 3);

      const closedMeta =
        job.status === "closed"
          ? `<span class="text-xs px-2 py-0.5 rounded-full bg-slate-100 text-slate-700 border border-slate-200">유지 ${job.open_days ?? "-"}일</span>`
          : "";
      const repostMeta =
        repostCount > 0
          ? `<span class="text-xs px-2 py-0.5 rounded-full bg-amber-50 text-amber-700 border border-amber-200">재공고 ${repostCount}회</span>`
          : "";
      const recommendMeta = job.is_recommended
        ? `<span class="text-xs font-semibold px-2 py-0.5 rounded-full bg-blue-50 text-blue-700 border border-blue-200">추천</span>`
        : "";
      const myStatusBadge = `<span class="text-xs px-2 py-0.5 rounded-full border ${statusBadgeColor(note.status)}">${escapeHtml(note.status)}</span>`;

      const proofLine =
        proofKeywords.length > 0
          ? `<p class="text-[11px] text-slate-500 truncate"><span class="font-semibold text-slate-600">경력증명서:</span> ${escapeHtml(proofKeywords.join(" · "))}</p>`
          : "";
      const warningChips = [
        ...redFlags.map((rf) => `<span class="text-[11px] px-1.5 py-0.5 rounded bg-rose-50 text-rose-700 border border-rose-200">🚨 ${escapeHtml(rf)}</span>`),
        ...barrierFlags.map((bf) => `<span class="text-[11px] px-1.5 py-0.5 rounded bg-orange-50 text-orange-800 border border-orange-200">⚠ ${escapeHtml(BARRIER_LABELS[bf] || bf)}</span>`),
      ];
      const barrierLine = warningChips.length > 0 ? `<div class="flex flex-wrap gap-1">${warningChips.join("")}</div>` : "";

      return `
        <article class="job-card bg-white rounded-xl border border-slate-200 p-4 flex flex-col justify-between gap-3 cursor-pointer" data-job-id="${escapeHtml(job.id)}">
          <div class="space-y-2.5">
            <div class="flex items-start justify-between gap-3">
              <div class="flex flex-wrap items-center gap-1.5">
                <span class="text-xs font-semibold px-2 py-0.5 rounded-full border ${trackMeta.cls}">${escapeHtml(trackMeta.label)}</span>
                <span class="text-xs font-medium px-2 py-0.5 rounded-full border ${bucketMeta.cls}">${escapeHtml(bucketMeta.label)}</span>
                ${recommendMeta}
                ${repostMeta}
                ${closedMeta}
              </div>
              <span class="shrink-0 text-sm font-bold px-2.5 py-1 rounded-lg ${scoreClass}">${job.total_score}점</span>
            </div>

            <div>
              <h3 class="text-base font-bold text-slate-900 leading-snug">${escapeHtml(job.title)}</h3>
              <p class="text-sm text-slate-600 mt-0.5">${escapeHtml(job.company_name)} · ${escapeHtml(locLabel)}${job.dorm_or_relocation_ok ? " · 기숙사 가능" : ""}</p>
            </div>

            <p class="text-xs text-slate-600 leading-relaxed">${escapeHtml(a.one_line_summary || "요약 정보 없음")}</p>
            ${proofLine}
            ${barrierLine}

            <div class="flex flex-wrap gap-1.5">
              ${handsOn.map((eq) => `<span class="text-[11px] px-2 py-0.5 rounded bg-sky-50 text-sky-700 border border-sky-100">${escapeHtml(eq)}</span>`).join("")}
            </div>
          </div>

          <div class="pt-3 border-t border-slate-100 flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500">
            <div class="flex flex-wrap items-center gap-1.5">
              <span class="text-[11px] px-1.5 py-0.5 rounded border ${shiftTierMeta.cls}">${escapeHtml(shiftTierMeta.label)}</span>
              <span>${escapeHtml(a.shift_type || job.work_type || "-")}</span>
              <span>·</span>
              <span>${escapeHtml(job.source)}</span>
              <span>·</span>
              <span>${job.status === "closed" ? `마감 ${formatDate(job.closed_at)}` : escapeHtml(job.deadline_raw || "채용시 마감")}</span>
            </div>
            <div class="flex items-center gap-1.5">
              ${note.memo ? `<span class="text-[11px] text-slate-400">메모 있음</span>` : ""}
              ${myStatusBadge}
            </div>
          </div>
        </article>
      `;
    })
    .join("");

  container.querySelectorAll("[data-job-id]").forEach((card) => {
    card.addEventListener("click", () => {
      const id = card.getAttribute("data-job-id");
      const target = filtered.find((j) => j.id === id);
      if (target) openModal(target);
    });
  });
}

function renderTagList(containerId, items, cls) {
  const el = document.getElementById(containerId);
  if (!items || items.length === 0) {
    el.innerHTML = `<span class="text-xs text-slate-400">없음</span>`;
    return;
  }
  el.innerHTML = items.map((item) => `<span class="text-xs px-2 py-0.5 rounded-full border ${cls}">${escapeHtml(item)}</span>`).join("");
}

function openModal(job) {
  state.selectedJob = job;
  const a = job.llm_analysis || {};
  const bd = a.score_breakdown || {};
  const note = getJobNote(job.id);

  document.getElementById("modal-title").textContent = job.title;
  document.getElementById("modal-subtitle").textContent = `${job.company_name} · ${job.work_address || "주소 미기재"}`;
  document.getElementById("modal-summary").textContent = a.one_line_summary || "요약 없음";
  document.getElementById("modal-origin-link").href = job.url || "#";
  document.getElementById("modal-total-score").textContent = `총점 ${job.total_score} / 100`;

  const jobTrack = job.track || a.track || "FM_BRIDGE";
  const trackMeta = TRACK_META[jobTrack] || TRACK_META.FM_BRIDGE;
  const badges = [
    `<span class="text-xs font-semibold px-2 py-0.5 rounded-full border ${trackMeta.cls}">${escapeHtml(trackMeta.label)}</span>`,
    `<span class="text-xs font-medium px-2 py-0.5 rounded-full bg-slate-100 text-slate-700">${escapeHtml(TIER_LABELS[a.facility_tier] || "미분류")}</span>`,
    job.is_recommended ? `<span class="text-xs font-semibold px-2 py-0.5 rounded-full bg-blue-50 text-blue-700 border border-blue-200">추천</span>` : "",
    job.status === "closed"
      ? `<span class="text-xs px-2 py-0.5 rounded-full bg-slate-200 text-slate-700">마감 (${job.open_days ?? "-"}일 유지)</span>`
      : `<span class="text-xs px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200">진행 중</span>`,
  ];
  document.getElementById("modal-badges").innerHTML = badges.join("");

  document.getElementById("modal-breakdown").innerHTML = BREAKDOWN_META.map((item) => {
    const val = Number(bd[item.key] ?? 0);
    const pct = item.max > 0 ? Math.max(0, Math.min(100, (Math.max(0, val) / item.max) * 100)) : 0;
    const isNeg = val < 0;
    const barColor = isNeg ? "bg-rose-500" : "bg-blue-600";
    const valClass = isNeg ? "text-rose-600 font-semibold" : "text-slate-800 font-semibold";
    const negPct = isNeg && item.min < 0 ? Math.min(100, (Math.abs(val) / Math.abs(item.min)) * 100) : pct;
    return `
      <div class="grid grid-cols-12 items-center gap-2 text-xs">
        <span class="col-span-4 text-slate-600">${item.label}</span>
        <div class="col-span-6 h-2 rounded-full bg-slate-100 overflow-hidden">
          <div class="h-full rounded-full ${barColor}" style="width: ${negPct}%;"></div>
        </div>
        <span class="col-span-2 text-right ${valClass}">${val > 0 ? `+${val}` : val}</span>
      </div>
    `;
  }).join("");

  const areaText = job.building_area_sqm != null ? `${Number(job.building_area_sqm).toLocaleString("ko-KR")}㎡` : "연면적 미확인";
  const purposeText = job.building_main_purpose || "주용도 미확인";
  const siteTypeText = job.site_type || "fm_large";
  document.getElementById("modal-building-spec").textContent = `${areaText} · ${purposeText} (${siteTypeText})`;
  document.getElementById("modal-building-status").textContent =
    job.building_lookup_status === "skipped"
      ? "조회 상태: skipped (OEM/IDC/유틸리티 면제 트랙)"
      : job.building_lookup_status === "fallback"
        ? "조회 상태: fallback (화이트리스트 폴백 통과)"
        : `조회 상태: ${job.building_lookup_status || "unknown"}`;

  const empRisk = EMPLOYMENT_RISK_LABELS[job.employment_risk || a.employment_risk || "unknown"] || "미확인";
  const dormText = job.dorm_or_relocation_ok ? " · 기숙사/사택 가능" : "";
  document.getElementById("modal-work-info").textContent = `${a.shift_type || job.work_type || "-"} · ${job.employment_type || empRisk}${dormText} · ${a.salary_summary || job.salary_raw || "급여 미기재"}`;
  document.getElementById("modal-deadline-info").textContent = `게시 ${formatDate(job.posted_at)} · 마감 ${job.status === "closed" ? formatDate(job.closed_at) : job.deadline_raw || "채용시 마감"}`;

  const modalEquipments = (job.hands_on_systems && job.hands_on_systems.length > 0)
    ? job.hands_on_systems
    : (a.hands_on_systems && a.hands_on_systems.length > 0)
      ? a.hands_on_systems
      : a.key_equipments;
  renderTagList("modal-equipments", modalEquipments, "bg-sky-50 text-sky-700 border-sky-200");
  renderTagList("modal-required-certs", a.required_certs, "bg-slate-50 text-slate-700 border-slate-200");
  renderTagList("modal-preferred-certs", a.preferred_certs, "bg-emerald-50 text-emerald-700 border-emerald-200");

  const combinedRisks = [
    ...((job.red_flags && job.red_flags.length > 0) ? job.red_flags : (a.red_flags || [])),
    ...(a.risk_flags || []),
  ];
  const riskWrap = document.getElementById("modal-risk-wrap");
  if (combinedRisks.length > 0) {
    riskWrap.classList.remove("hidden");
    renderTagList("modal-risk-flags", combinedRisks, "bg-amber-50 text-amber-800 border-amber-200");
  } else {
    riskWrap.classList.add("hidden");
  }

  const interviewCheck = job.interview_check || a.interview_check || "";
  const interviewWrap = document.getElementById("modal-interview-wrap");
  if (interviewCheck) {
    interviewWrap.classList.remove("hidden");
    document.getElementById("modal-interview-check").textContent = interviewCheck;
  } else {
    interviewWrap.classList.add("hidden");
  }

  const series = job.series || {};
  const history = series.history || [];
  document.getElementById("modal-series-summary").textContent =
    series.repost_count > 0
      ? `과거 ${series.repost_count}회 재공고됨 / 평균 ${series.avg_open_days ?? "-"}일 유지`
      : "재공고 이력 없음";

  document.getElementById("modal-timeline").innerHTML = history
    .map(
      (h) => `
      <li class="relative">
        <div class="font-medium text-slate-800">${escapeHtml(h.title)} <span class="text-slate-400">(${escapeHtml(h.source)})</span></div>
        <div class="text-slate-500">
          게시 ${formatDate(h.posted_at || h.first_seen_at)} ~ ${h.status === "closed" ? `마감 ${formatDate(h.closed_at)}` : "진행 중"}
          · 유지 ${h.open_days ?? "-"}일 · ${h.total_score}점
        </div>
      </li>
    `
    )
    .join("");

  document.getElementById("modal-user-status").value = note.status;
  document.getElementById("modal-user-memo").value = note.memo;
  document.getElementById("modal-memo-saved-at").textContent = note.updated_at ? `마지막 저장: ${formatDateTime(note.updated_at)}` : "";

  document.getElementById("detail-modal").classList.remove("hidden");
}

function closeModal() {
  document.getElementById("detail-modal").classList.add("hidden");
  state.selectedJob = null;
}

function handleSaveMemo() {
  if (!state.selectedJob) return;
  const status = document.getElementById("modal-user-status").value;
  const memo = document.getElementById("modal-user-memo").value.trim();
  const updatedAt = new Date().toISOString();
  state.notes[state.selectedJob.id] = { status, memo, updated_at: updatedAt };
  saveNotes();
  document.getElementById("modal-memo-saved-at").textContent = `마지막 저장: ${formatDateTime(updatedAt)}`;
  renderJobs();
  showBanner("개인 상태 및 메모를 저장했습니다.", "success");
}

function handleExportNotes() {
  const payload = {
    exported_at: new Date().toISOString(),
    schema: STORAGE_KEY,
    notes: state.notes,
  };
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `infra-radar-notes-${formatDate(new Date().toISOString())}.json`;
  a.click();
  URL.revokeObjectURL(url);
  showBanner("내 메모 JSON 파일을 백업했습니다.", "success");
}

function handleImportNotes(file) {
  if (!file) return;
  const reader = new FileReader();
  reader.onload = () => {
    try {
      const parsed = JSON.parse(String(reader.result || "{}"));
      const imported = parsed.notes && typeof parsed.notes === "object" ? parsed.notes : parsed;
      if (!imported || typeof imported !== "object" || Array.isArray(imported)) {
        throw new Error("유효하지 않은 메모 JSON 형식입니다.");
      }
      state.notes = { ...state.notes, ...imported };
      saveNotes();
      renderJobs();
      if (state.selectedJob) {
        const note = getJobNote(state.selectedJob.id);
        document.getElementById("modal-user-status").value = note.status;
        document.getElementById("modal-user-memo").value = note.memo;
      }
      showBanner(`메모 ${Object.keys(imported).length}건을 복원했습니다.`, "success");
    } catch (err) {
      showBanner(`메모 복원 실패: ${err.message}`, "error");
    }
  };
  reader.readAsText(file, "utf-8");
}

function switchTab(tab) {
  state.activeTab = tab;
  const openBtn = document.getElementById("tab-open");
  const closedBtn = document.getElementById("tab-closed");
  if (tab === "open") {
    openBtn.classList.add("tab-active");
    openBtn.setAttribute("aria-selected", "true");
    closedBtn.classList.remove("tab-active");
    closedBtn.setAttribute("aria-selected", "false");
  } else {
    closedBtn.classList.add("tab-active");
    closedBtn.setAttribute("aria-selected", "true");
    openBtn.classList.remove("tab-active");
    openBtn.setAttribute("aria-selected", "false");
  }
  renderJobs();
}

function bindEvents() {
  document.getElementById("tab-open").addEventListener("click", () => switchTab("open"));
  document.getElementById("tab-closed").addEventListener("click", () => switchTab("closed"));

  document.querySelectorAll(".track-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.activeTrack = btn.getAttribute("data-track") || "";
      document.querySelectorAll(".track-tab").forEach((el) => el.classList.remove("track-tab-active"));
      btn.classList.add("track-tab-active");
      renderJobs();
    });
  });

  ["filter-search", "filter-tier", "filter-shift", "filter-location", "filter-my-status", "filter-entry-only", "filter-include-bridge", "filter-bucket", "filter-stretch-mode", "filter-min-score"].forEach((id) => {
    const el = document.getElementById(id);
    const evt = id === "filter-search" ? "input" : "change";
    el.addEventListener(evt, renderJobs);
  });

  document.getElementById("btn-reset-filters").addEventListener("click", () => {
    document.getElementById("filter-search").value = "";
    document.getElementById("filter-tier").value = "";
    document.getElementById("filter-shift").value = "";
    document.getElementById("filter-location").value = "";
    document.getElementById("filter-my-status").value = "";
    document.getElementById("filter-bucket").value = "";
    document.getElementById("filter-stretch-mode").value = "";
    document.getElementById("filter-min-score").value = "";
    document.getElementById("filter-entry-only").checked = false;
    document.getElementById("filter-include-bridge").checked = true;
    renderJobs();
  });

  document.getElementById("modal-close").addEventListener("click", closeModal);
  document.getElementById("modal-backdrop").addEventListener("click", closeModal);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeModal();
  });
  document.getElementById("btn-save-memo").addEventListener("click", handleSaveMemo);

  document.getElementById("btn-export-notes").addEventListener("click", handleExportNotes);
  document.getElementById("btn-import-notes").addEventListener("click", () => {
    document.getElementById("input-import-notes").click();
  });
  document.getElementById("input-import-notes").addEventListener("change", (e) => {
    const file = e.target.files?.[0];
    handleImportNotes(file);
    e.target.value = "";
  });
}

async function init() {
  bindEvents();
  try {
    const res = await fetch("./data/jobs.json", { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    state.data = await res.json();
    renderSummary();
    renderJobs();
  } catch (err) {
    showBanner(`데이터 로드 실패 (./data/jobs.json): ${err.message}`, "error");
    document.getElementById("empty-state").classList.remove("hidden");
  }
}

init();
