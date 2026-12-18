import aliases from "./country-aliases.json" with { type: "json" };
/* Suggestions belong to the review copy, never to the underlying source data. */
export const ReviewInferences = (() => {
  "use strict";

  const regions = new Intl.DisplayNames(["en"], { type: "region" });
  const codes = ("AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR BS BT BV BW BY BZ " +
    "CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO FR " +
    "GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO JP " +
    "KE KG KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ " +
    "NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW PY QA RE RO RS RU RW SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ " +
    "TC TD TF TG TH TJ TK TL TM TN TO TR TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI VN VU WF WS YE YT ZA ZM ZW").split(" ");
  const countries = new Map(codes.map(code => {
    const name = regions.of(code);
    return [name.toLowerCase(), name];
  }));
  for (const [alias, country] of Object.entries({
    "united states of america": "United States of America", usa: "United States of America",
    us: "United States of America", uk: "United Kingdom", "republic of korea": "Republic of Korea",
    "people's republic of china": "People's Republic of China", "turkey": "Turkey",
    "uae": "United Arab Emirates", "viet nam": "Viet Nam",
  })) countries.set(alias, country);

  function addressCountry(address) {
    // Only a complete country component. Two-letter state codes like CA or IN
    // and place names embedded in a street or postal code are ambiguous.
    const tail = String(address || "").split(/[,\n]/).pop().trim().replace(/\./g, "").toLowerCase();
    return countries.get(tail) || "";
  }

  const byName = new Map(codes.map(code => [regions.of(code).toLowerCase(), code]));
  function countryCode(value) {
    const key = String(value || "").trim().replace(/’/g, "'").replace(/\./g, "").toLowerCase();
    return byName.get(key) || (Object.hasOwn(aliases, key) && aliases[key]) || (key.length === 2 ? key.toUpperCase() : value);
  }

  function needsEnglish(value) {
    return /[\u0400-\u052f\u0590-\u06ff\u0900-\u0e7f\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]/.test(String(value || ""));
  }

  function validPCT(value) {
    return !String(value || "").trim() || /PCT/i.test(String(value));
  }

  function publication(data) {
    const present = value => !["", "-", "–", "—"].includes(String(value ?? "").trim());
    const missing = ["international_publication_no", "publication_date"].filter(key => !present(data[key]));
    const hasDetails = missing.length < 2;
    const status = ["published", "unpublished", "unknown"].includes(data.pct_publication_status)
      ? data.pct_publication_status : hasDetails ? "published" : "unknown";
    const conflict = status === "unpublished" && hasDetails;
    let note = "";
    if (conflict) note = "Review required: Not published conflicts with the publication details. Check the record, then change the selection or clear the incorrect details.";
    else if (status === "unknown") note = "Review required: RO/101 does not establish current publication status. Confirm whether the PCT application is published. If left unconfirmed, Form 3 will say Publication status not confirmed.";
    else if (status === "published" && missing.length) note = "Review required: Published is selected, but " +
      missing.map(key => key === "publication_date" ? "the publication date" : "the WO publication number").join(" and ") +
      (missing.length === 1 ? " is" : " are") + " missing. Check the publication record and enter the missing details.";
    return { status, missing: status === "unpublished" ? [] : missing, conflict, note };
  }

  function samePeople(applicants, inventors) {
    const names = people => people.map(p => (p.name || "").toLowerCase()
      .replace(/[.,]/g, " ").trim().split(/\s+/).sort().join(" ")).sort();
    const a = names(applicants), b = names(inventors);
    if (!a.length || !b.length || a.includes("") || b.includes("")) return null;
    return a.length === b.length && a.every((name, i) => name === b[i]);
  }

  function annotation(reason, original, hasRequest) {
    const label = original ? (reason ? "Translated and inferred. " : "Translated. ") : "Inferred. ";
    let message = original ? "English translation. Original source text: " + original + ". Verify the wording. " : "";
    if (reason) message += reason.replace(/[. ]+$/, "") + ". " +
      (hasRequest ? "Not stated explicitly in the RO/101." : "No explicit value found in the source.");
    return { label, message };
  }

  function priority(data) {
    const source = data.priority_details || {};
    const result = { ...source, _inferred: { ...source._inferred } };
    if (source.country || source.application_number || source.filing_date) {
      const names = (data.applicants || []).map(a => a.name).filter(Boolean).join(", ");
      for (const [key, value] of [["applicant_name", names], ["title", data.title_of_invention]]) {
        if (!result[key] && value) {
          result[key] = value;
          result._inferred[key] = "Copied from the PCT application. Check against the earlier filing";
        }
      }
    }
    return result;
  }

  function suggest(person) {
    const country = addressCountry(person.address);
    if (!country) return person;
    const result = { ...person, _inferred: { ...person._inferred } };
    for (const field of ["nationality", "country_of_residence"]) {
      if (!String(person[field] || "").trim()) {
        result[field] = countryCode(country);
        result._inferred[field] = "Country in the inventor’s postal address";
      }
    }
    return result;
  }
  return { publication, needsEnglish, validPCT, annotation, suggest, samePeople, addressCountry, countryCode, priority };
})();
