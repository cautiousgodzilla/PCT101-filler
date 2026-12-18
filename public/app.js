/* PCT -> FORM 1 filler front-end */
import { ReviewInferences } from "./inferences.js";
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  let nextNoteId = 0;
  let hasRequest = false;

  function reviewCount() {
    const count = $("reviewForm").querySelectorAll(".inferred").length;
    const summary = $("inferenceSummary");
    summary.classList.toggle("hidden", !count);
    summary.textContent = count ? `${count} inferred or translated ${count === 1 ? "value" : "values"} highlighted. Verify or edit each suggestion before generating. An address alone does not establish nationality or residence.` : "";
    return count;
  }

  function clearSuggestion(input) {
    input.classList.remove("inferred");
    input.removeAttribute("aria-describedby");
    input.parentElement.querySelector(".inference-note")?.remove();
  }

  function flag(input, reason, original) {
    clearSuggestion(input);
    if ((!reason && !original) || !input.value) return;
    const note = document.createElement("span");
    note.id = "inference-" + (++nextNoteId);
    note.className = "inference-note";
    const label = document.createElement("strong");
    const annotation = ReviewInferences.annotation(reason, original, hasRequest);
    label.textContent = annotation.label;
    note.append(label, annotation.message);
    const confirm = document.createElement("button");
    confirm.type = "button";
    confirm.textContent = "Verified";
    confirm.addEventListener("click", () => {
      clearSuggestion(input);
      reviewCount();
      input.focus();
    });
    note.append(confirm);
    input.classList.add("inferred");
    input.setAttribute("aria-describedby", note.id);
    input.after(note);
  }

  $("reviewForm").addEventListener("input", event => {
    if (event.target.classList.contains("inferred")) {
      clearSuggestion(event.target);
      reviewCount();
    }
  });

  function personRow(kind, p = {}) {
    const block = document.createElement("div");
    block.className = "row-block";
    block.dataset.kind = kind;
    block.innerHTML = `
      <button type="button" class="btn-danger rm">Remove</button>
      <div class="grid g2">
        <div class="field"><label>Name in full</label><input type="text" class="f-name" /></div>
        <div class="field"><label>Nationality</label><input type="text" class="f-nationality" /></div>
      </div>
      <div class="grid g2">
        <div class="field"><label>Country of residence</label><input type="text" class="f-country" /></div>
        <div class="field"><label></label></div>
      </div>
      <div class="field"><label>Address (comma kept before country)</label><textarea class="f-address"></textarea></div>
    `;
    block.querySelector(".f-name").value = p.name || "";
    block.querySelector(".f-nationality").value = ReviewInferences.countryCode(p.nationality) || "";
    block.querySelector(".f-country").value = ReviewInferences.countryCode(p.country_of_residence) || "";
    block.querySelector(".f-address").value = p.address || "";
    for (const [field, selector] of Object.entries({
      name: ".f-name", nationality: ".f-nationality", country_of_residence: ".f-country", address: ".f-address"
    })) flag(block.querySelector(selector), p._inferred?.[field], p._translated?.[field]);
    block.querySelector(".rm").addEventListener("click", () => {
      block.remove();
      suggestIdentity();
    });
    return block;
  }

  function addPerson(kind, data) {
    $(kind === "applicant" ? "applicants" : "inventors").appendChild(personRow(kind, data));
  }

  function collectPeople(containerId) {
    return Array.from($(containerId).querySelectorAll(".row-block")).map((b) => ({
      name: b.querySelector(".f-name").value.trim(),
      nationality: ReviewInferences.countryCode(b.querySelector(".f-nationality").value.trim()),
      country_of_residence: ReviewInferences.countryCode(b.querySelector(".f-country").value.trim()),
      address: b.querySelector(".f-address").value.trim(),
    })).filter((p) => p.name || p.address);
  }

  function validatePCT() {
    const input = $("international_application_no");
    input.setCustomValidity(ReviewInferences.validPCT(input.value) ? "" :
      "The PCT application number may have been incorrectly identified because it does not include PCT. Check the international application number for Form 1 Section 9 against the source.");
  }
  $("international_application_no").addEventListener("input", validatePCT);

  function publicationReview() {
    return ReviewInferences.publication({
      pct_publication_status: $("pct_publication_status").value,
      international_publication_no: $("international_publication_no").value,
      publication_date: $("publication_date").value,
    });
  }

  function updatePublicationReview() {
    const review = publicationReview();
    const note = $("publicationReview");
    note.textContent = review.note;
    note.classList.toggle("hidden", !review.note);
    $("pct_publication_status").classList.toggle("publication-review", review.status === "unknown" || review.conflict);
    for (const key of ["international_publication_no", "publication_date"]) {
      $(key).classList.toggle("publication-review", review.conflict || review.missing.includes(key));
      if (review.note) $(key).setAttribute("aria-describedby", "publicationReview");
      else if ($(key).getAttribute("aria-describedby") === "publicationReview") $(key).removeAttribute("aria-describedby");
    }
  }
  $("pct_publication_status").addEventListener("change", updatePublicationReview);
  for (const key of ["international_publication_no", "publication_date"]) {
    $(key).addEventListener("input", updatePublicationReview);
  }
  updatePublicationReview();

  function validateEnglish(input) {
    input.setCustomValidity(ReviewInferences.needsEnglish(input.value) ?
      "This field still needs an English translation. Review it before generating forms." : "");
  }
  const englishFields = "#title_of_invention, #pr_title, #pr_applicant_name, .f-name, .f-address, .f-nationality, .f-country";
  $("reviewForm").addEventListener("input", event => {
    if (event.target.matches(englishFields)) validateEnglish(event.target);
  });

  function fillForm(d) {
    d = d || {};
    hasRequest = Boolean(d._meta?.ro101 || d.is_ro101);
    $("title_of_invention").value = d.title_of_invention || "";
    $("international_application_no").value = d.international_application_no || "";
    validatePCT();
    $("international_filing_date").value = d.international_filing_date || "";
    for (const key of ["international_publication_no", "publication_date", "india_publication_date", "claims_count", "drawings_count"]) {
      $(key).value = d[key] ?? "";
      flag($(key), d._inferred?.[key], d._translated?.[key]);
    }
    $("pct_publication_status").value = ReviewInferences.publication(d).status;
    updatePublicationReview();
    const pr = ReviewInferences.priority(d);
    $("pr_country").value = pr.country || "";
    $("pr_application_number").value = pr.application_number || "";
    $("pr_filing_date").value = pr.filing_date || "";
    $("pr_applicant_name").value = pr.applicant_name || "";
    $("pr_title").value = pr.title || "";
    $("pr_ipc").value = pr.ipc || "";
    $("category_of_applicant").value = d.category_of_applicant || "Other than Natural Person";
    if (d.application_number) $("application_number").value = d.application_number;
    if (d.filing_date) $("filing_date").value = d.filing_date;
    ["description_pages", "claims_pages_listed", "abstract_pages_listed", "drawings_pages_listed"].forEach((k) => {
      $(k).value = d[k] ?? "";
      flag($(k), d._inferred?.[k], d._translated?.[k]);
    });
    for (const key of ["title_of_invention", "international_application_no", "international_filing_date", "application_number", "filing_date"]) {
      flag($(key), d._inferred?.[key], d._translated?.[key]);
    }
    for (const key of ["country", "application_number", "filing_date", "applicant_name", "title", "ipc"]) {
      flag($("pr_" + key), pr._inferred?.[key], pr._translated?.[key]);
    }
    flag($("category_of_applicant"), d.category_of_applicant
      ? d._inferred?.category_of_applicant : "Default applicant category");

    $("applicants").innerHTML = "";
    (d.applicants && d.applicants.length ? d.applicants : [{}]).forEach((a) => addPerson("applicant", a));
    $("inventors").innerHTML = "";
    (d.inventors && d.inventors.length ? d.inventors : [{}]).forEach((i) => addPerson("inventor", ReviewInferences.suggest(i)));
    $("reviewForm").querySelectorAll(englishFields).forEach(validateEnglish);
    suggestIdentity();
  }

  function suggestIdentity() {
    const natural = $("category_of_applicant").value === "Natural Person";
    const same = ReviewInferences.samePeople(collectPeople("applicants"), collectPeople("inventors"));
    $("inventors_same").value = natural && same !== false ? "yes" : "no";
    flag($("inventors_same"), natural && same === false
      ? "Applicant and inventor names differ. Check the names and this selection"
      : "Based on applicant category. Verify all names match before choosing Yes");
    reviewCount();
  }
  $("category_of_applicant").addEventListener("change", suggestIdentity);
  $("reviewForm").addEventListener("change", event => {
    if (event.target.matches(".f-name")) suggestIdentity();
    if (event.target.matches(".f-nationality, .f-country")) {
      event.target.value = ReviewInferences.countryCode(event.target.value);
    }
  });

  function collectForm() {
    const num = (id) => $(id).value.trim() === "" ? "" : parseInt($(id).value, 10);
    const forms = Array.from(document.querySelectorAll(".form-chk:checked")).map((c) => c.value);
    return {
      forms,
      title_of_invention: $("title_of_invention").value.trim(),
      international_application_no: $("international_application_no").value.trim(),
      international_filing_date: $("international_filing_date").value.trim(),
      category_of_applicant: $("category_of_applicant").value,
      inventors_same: $("inventors_same").value === "yes",
      international_publication_no: $("international_publication_no").value.trim(),
      publication_date: $("publication_date").value.trim(),
      pct_publication_status: $("pct_publication_status").value,
      india_publication_date: $("india_publication_date").value.trim(),
      application_number: $("application_number").value.trim(),
      filing_date: $("filing_date").value.trim(),
      signing_date: $("signing_date").value.trim(),
      firm_mobile: $("firm_mobile").value.trim(),
      form18_fax: $("form18_fax").value.trim(),
      priority_details: {
        country: $("pr_country").value.trim(),
        application_number: $("pr_application_number").value.trim(),
        filing_date: $("pr_filing_date").value.trim(),
        applicant_name: $("pr_applicant_name").value.trim(),
        title: $("pr_title").value.trim(),
        ipc: $("pr_ipc").value.trim(),
      },
      applicants: collectPeople("applicants"),
      inventors: collectPeople("inventors"),
      claims_count: num("claims_count"),
      drawings_count: num("drawings_count"),
      description_pages: num("description_pages"),
      claims_pages_listed: num("claims_pages_listed"),
      abstract_pages_listed: num("abstract_pages_listed"),
      drawings_pages_listed: num("drawings_pages_listed"),
    };
  }

  const fileToB64 = (file) =>
    new Promise((resolve, reject) => {
      const r = new FileReader();
      r.onload = () => resolve(String(r.result).split(",", 2)[1]);
      r.onerror = reject;
      r.readAsDataURL(file);
    });

  let previewUrl = null;
  let previewSources = [];

  function clearPreviewUrl() {
    const frame = $("pdfPreview");
    frame.removeAttribute("src");
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    previewUrl = null;
  }

  function showPreview(index) {
    const source = previewSources[index];
    if (!source) return;
    clearPreviewUrl();
    previewUrl = URL.createObjectURL(source.file);
    $("pdfPreview").src = previewUrl;
    $("pdfPreviewOpen").href = previewUrl;
  }

  function togglePreview(open) {
    $("sourceViewer").classList.toggle("hidden", !open);
    $("reviewForm").classList.toggle("review-with-source", open);
    $("toggleSource").setAttribute("aria-expanded", String(open));
    $("toggleSource").textContent = open ? "Hide source PDF" : "Show source PDF";
  }

  function setPreviewSources(sources) {
    previewSources = sources;
    $("toggleSource").classList.toggle("hidden", !sources.length);
    togglePreview(Boolean(sources.length));
    const picker = $("pdfPreviewPicker");
    picker.replaceChildren();
    if (!sources.length) {
      clearPreviewUrl();
      return;
    }
    sources.forEach((source, index) => picker.add(new Option(source.name, String(index))));
    showPreview(0);
  }

  function showDownloadedRo101(blob, name) {
    const uploads = Array.from($("pdfs").files).map((file) => ({ name: file.name, file }));
    const downloaded = new File([blob], name, { type: "application/pdf" });
    setPreviewSources(uploads.concat({ name: `${name} (downloaded)`, file: downloaded }));
    $("pdfPreviewPicker").value = String(previewSources.length - 1);
    showPreview(previewSources.length - 1);
  }

  function setStatus(el, msg, cls) {
    el.className = cls || "";
    el.textContent = msg;
    if (cls === "status-busy") {
      const spinner = document.createElement("span");
      spinner.className = "spin";
      el.prepend(spinner, " ");
    }
  }

  // ---- events ----
  $("pdfs").addEventListener("change", () => {
    const files = Array.from($("pdfs").files);
    const names = files.map((f) => f.name);
    $("filelist").textContent = names.length ? "Attached: " + names.join(", ") : "";
    setPreviewSources(files.map((file) => ({ name: file.name, file })));
  });

  $("pdfPreviewPicker").addEventListener("change", () => showPreview(Number($("pdfPreviewPicker").value)));
  window.addEventListener("beforeunload", clearPreviewUrl);

  addPerson("applicant");
  addPerson("inventor");
  $("toggleSource").addEventListener("click", () => togglePreview($("sourceViewer").classList.contains("hidden")));
  $("hideSource").addEventListener("click", () => {
    togglePreview(false);
    $("toggleSource").focus({ preventScroll: true });
  });
  $("form2").addEventListener("change", () => $("specField").classList.toggle("hidden", !$("form2").checked));
  $("specification").addEventListener("change", () => $("clearSpec").classList.toggle("hidden", !$("specification").files.length));
  $("clearSpec").addEventListener("click", () => {
    $("specification").value = "";
    $("clearSpec").classList.add("hidden");
  });

  // Download the RO/101 Request form PDF via the PatentScope browser scraper.
  $("btnRo101").addEventListener("click", async () => {
    const status = $("status");
    const num = $("pct_number").value.trim();
    if (!num) {
      setStatus(status, "Enter the international / publication number first.", "status-err");
      return;
    }
    setStatus(status, "Fetching RO/101 from PatentScope…", "status-busy");
    $("btnRo101").disabled = true;
    try {
      const res = await fetch(`/api/scrape?docId=${encodeURIComponent(num)}&pdf=1`, { headers: await Auth.getAuthHeader() });
      const d = await res.json().catch(() => ({}));
      if (!res.ok || !d.ok) {
        throw new Error((d.notes && d.notes.join("; ")) || d.error || "PatentScope scrape failed.");
      }
      if (!d.ro101 || !d.ro101.pdf_base64) {
        const link = d.ro101 && d.ro101.href;
        if (link) { window.open(link, "_blank"); setStatus(status, "Opened the RO/101 link in a new tab (PDF bytes unavailable).", "status-ok"); return; }
        throw new Error("RO/101 PDF link not found on the page.");
      }
      const bin = atob(d.ro101.pdf_base64);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      const blob = new Blob([bytes], { type: "application/pdf" });
      const filename = `RO101_${num.replace(/[^A-Za-z0-9]/g, "_")}.pdf`;
      showDownloadedRo101(blob, filename);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      setStatus(status, `✓ RO/101 PDF downloaded (${(d.ro101.pdf_bytes / 1024).toFixed(0)} KB).`, "status-ok");
    } catch (e) {
      setStatus(status, "✗ RO/101 download failed: " + e.message, "status-err");
    } finally {
      $("btnRo101").disabled = false;
    }
  });

  $("btnExtract").addEventListener("click", async () => {
    const status = $("status");
    const pct = $("pct_number").value.trim();
    const files = Array.from($("pdfs").files);
    if (!pct && !files.length) {
      setStatus(status, "Enter a number or attach at least one PDF.", "status-err");
      return;
    }
    $("btnExtract").disabled = true;
    try {
      const pdfs = await Promise.all(
        files.map(async (f) => ({ name: f.name, mime: f.type || "application/pdf", data: await fileToB64(f) }))
      );

      // 1) PRIMARY: scrape the live PatentScope page (rendered text + RO/101 PDF).
      let biblioText = "";
      const preNotes = [];
      if (pct) {
        setStatus(status, "Reading PatentScope…", "status-busy");
        try {
          const sres = await fetch(`/api/scrape?docId=${encodeURIComponent(pct)}&pdf=1`, { headers: await Auth.getAuthHeader() });
          const sd = await sres.json().catch(() => ({}));
          if (sd && sd.ok) {
            biblioText = sd.biblio_text || "";
            preNotes.push("PatentScope page scraped.");
            if (sd.ro101 && sd.ro101.pdf_base64) {
              const roName = `RO101_${pct.replace(/[^A-Za-z0-9]/g, "_")}.pdf`;
              pdfs.push({ name: roName, mime: "application/pdf", data: sd.ro101.pdf_base64 });
              try {
                const bin = atob(sd.ro101.pdf_base64);
                const bytes = new Uint8Array(bin.length);
                for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
                showDownloadedRo101(new Blob([bytes], { type: "application/pdf" }), roName);
              } catch (_) { /* extraction can continue even if only the preview fails */ }
              preNotes.push("RO/101 PDF retrieved from PatentScope.");
            }
          } else {
            preNotes.push("PatentScope unavailable" + (sd && sd.notes && sd.notes.length ? " (" + sd.notes.join("; ") + ")" : "") + " — using fallback.");
          }
        } catch (e) {
          preNotes.push("PatentScope scrape error: " + e.message + " — using fallback.");
        }
      }

      // 2) Extract structured fields from PatentScope and PDF text via Ollama Cloud.
      setStatus(status, pdfs.length ? "Reading PDFs one page at a time…" : "Extracting bibliographic fields…", "status-busy");
      const res = await fetch("/api/extract", {
        method: "POST",
        headers: { "Content-Type": "application/json", ...(await Auth.getAuthHeader()) },
        body: JSON.stringify({ pct_number: pct, biblio_text: biblioText, pdfs }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Extraction failed");
      const meta = data._meta || {};
      const notes = preNotes.concat(meta.notes || []).map((n) => "• " + n);
      if (meta.status === "empty" || (!meta.status && !data.title_of_invention && !data.applicants?.length)) {
        setStatus(status, ["No fields extracted. Your entries are unchanged.", ...notes].join("\n"), "status-err");
        return;
      }
      const partial = meta.status === "partial";
      fillForm(data);
      setStatus(status, [partial ? "Partial extraction. Review the details below." : "Data extracted. Review each field.", ...notes].join("\n"),
        partial ? "status-partial" : "status-ok");
    } catch (e) {
      setStatus(status, "✗ " + e.message + " — you can still fill the form manually.", "status-err");
    } finally {
      $("btnExtract").disabled = false;
    }
  });

  document.addEventListener("click", (e) => {
    const add = e.target.dataset && e.target.dataset.add;
    if (add) addPerson(add, {});
  });

  $("reviewForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = collectForm();
    const publication = publicationReview();
    const reviewPublication = payload.forms.includes("3") && Boolean(payload.international_application_no ||
      payload.international_publication_no || payload.publication_date || publication.status !== "unknown");
    if (reviewPublication && publication.conflict) {
      setStatus($("genstatus"), publication.note, "status-err");
      $("pct_publication_status").focus();
      return;
    }
    const count = reviewCount();
    const reviewNotes = [];
    if (count) reviewNotes.push(`${count} inferred or translated ${count === 1 ? "value remains" : "values remain"} unverified. Generated forms will use these values without highlighting.`);
    if (reviewPublication && publication.note) reviewNotes.push(publication.note);
    if (reviewNotes.length && !window.confirm(reviewNotes.join("\n\n") + "\n\nContinue?")) {
      (reviewPublication && publication.note ? $("pct_publication_status") : $("reviewForm").querySelector(".inferred")).focus();
      return;
    }
    const gs = $("genstatus");
    setStatus(gs, "Generating…", "status-busy");
    $("btnGenerate").disabled = true;
    try {
      for (const person of [...payload.applicants, ...payload.inventors]) {
        for (const key of ["nationality", "country_of_residence"]) {
          if (person[key] && !/^[A-Z]{2}$/.test(person[key])) {
            throw new Error("Check " + key.replaceAll("_", " ") + " for " + (person.name || "this person") +
              ". Enter a two-letter country code or leave it blank for review.");
          }
        }
      }
      payload.include_signature = !$("includeSignatureField").classList.contains("hidden") && $("include_signature").checked;
      if (!payload.forms.length) throw new Error("Select at least one form to generate.");
      const spec = $("specification").files[0];
      if (spec && payload.forms.includes("2")) {
        if (!/\.docx$/i.test(spec.name) || !spec.size || spec.size > 15 * 1024 * 1024)
          throw new Error("Choose a non-empty .docx specification up to 15 MB.");
        payload.specification = await fileToB64(spec);
      }
      const res = await fetch("/api/generate", {
        method: "POST",
        headers: { "Content-Type": "application/json", ...(await Auth.getAuthHeader()) },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.error || "Generation failed");
      }
      const blob = await res.blob();
      const cd = res.headers.get("Content-Disposition") || "";
      const m = cd.match(/filename="?([^"]+)"?/);
      const filename = m ? m[1] : "Form_1.docx";
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      setStatus(gs, "✓ Downloaded " + filename, "status-ok");
    } catch (e) {
      setStatus(gs, "✗ " + e.message, "status-err");
    } finally {
      $("btnGenerate").disabled = false;
    }
  });

  // ---- auth gate + user bar (no-op when Supabase isn't configured) ----
  (async () => {
    if (!(await Auth.requireAuthOrRedirect("/login.html"))) return; // redirected
    if (!(await Auth.isConfigured())) return; // auth disabled -> nothing to show
    const user = await Auth.getUser();
    const bar = $("userbar");
    if (user && bar) {
      $("includeSignatureField").classList.remove("hidden");
      bar.innerHTML =
        '<span style="opacity:.9">' + (user.email || "signed in") + '</span> ' +
        '<a href="/profile.html" style="margin-left:8px;color:#dbeafe;font-size:12px;">Firm profile</a> ' +
        '<button id="btnSignOut" style="margin-left:8px;cursor:pointer;border:1px solid #ffffff66;background:transparent;color:#fff;border-radius:6px;padding:4px 10px;font-size:12px;">Sign out</button>';
      document.getElementById("btnSignOut").addEventListener("click", async () => {
        await Auth.signOut();
        window.location.href = "/login.html";
      });
    }
  })();
})();
