import test from "node:test";
import assert from "node:assert/strict";
import { ReviewInferences } from "../public/inferences.js";
const { suggest, addressCountry } = ReviewInferences;

test("missing inventor fields are labelled suggestions, with the source left intact", () => {
  const source = { address: "Bengaluru, India", nationality: "", country_of_residence: "" };
  const result = suggest(source);
  assert.equal(result.nationality, "IN");
  assert.equal(result.country_of_residence, "IN");
  assert.deepEqual(Object.keys(result._inferred), ["nationality", "country_of_residence"]);
  assert.equal(source.nationality, "");
});

test("explicit details override the address and unrelated reasons survive", () => {
  const result = suggest({ nationality: "IN", address: "Plano, Texas 75093, United States of America",
    _inferred: { name: "Name on another page" } });
  assert.equal(result.nationality, "IN");
  assert.equal(result.country_of_residence, "US");
  assert.deepEqual(Object.keys(result._inferred), ["name", "country_of_residence"]);
});

test("ambiguous or absent address endings do not supply a country", () => {
  for (const value of [undefined, "", "California, CA", "10 India Road", "City, IN", "Plano, TX 75093"])
    assert.equal(addressCountry(value), "");
  assert.equal(addressCountry("Plano, U.S.A."), "United States of America");
  assert.equal(addressCountry("Tokyo\nJapan"), "Japan");
});

test("only missing priority values are suggested when there is a priority claim", () => {
  const base = { applicants: [{name: "Example"}], title_of_invention: "Sensor" };
  assert.equal(ReviewInferences.priority(base).title, undefined);
  const p = ReviewInferences.priority({...base, priority_details: { country: "SE", title: "Earlier" }});
  assert.equal(p.title, "Earlier");
  assert.equal(p.applicant_name, "Example");
  assert.deepEqual(Object.keys(p._inferred), ["applicant_name"]);
  assert.equal(ReviewInferences.countryCode("China"), "CN");
  assert.equal(ReviewInferences.countryCode("Sweden"), "SE");
});

test("country adjectives map to codes without guessing ambiguous nationalities", () => {
  for (const [source, expected] of Object.entries({
    Swedish: "SE", Singaporean: "SG", Spanish: "ES", Brazilian: "BR", Korean: "Korean", "South Korean": "KR"
  })) assert.equal(ReviewInferences.countryCode(source), expected);
});

test("identity compares both lists, allowing name and list order to differ", () => {
  const people = (...names) => names.map(name => ({name}));
  const compare = ReviewInferences.samePeople;
  assert.equal(compare(people("Ali Test"), people("TEST, Ali")), true);
  assert.equal(compare(people("A", "B"), people("B", "A")), true);
  assert.equal(compare(people("A", "B"), people("B")), false);
  assert.equal(compare(people("A"), people("B")), false);
  assert.equal(compare([], people("A")), null);
});

test("translations display their original text without claiming the source is absent", () => {
  const note = ReviewInferences.annotation("", "用于无线通信的方法和装置", true);
  assert.equal(note.label, "Translated. ");
  assert.ok(note.message.includes("Original source text: 用于无线通信的方法和装置"));
  assert.ok(!note.message.includes("Not stated explicitly"));
  const both = ReviewInferences.annotation("Copied priority title", "原始标题", true);
  assert.equal(both.label, "Translated and inferred. ");
  assert.ok(both.message.includes("Copied priority title"));
});

test("PCT identifiers require PCT and preserve other prefixed codes", () => {
  for (const number of ["", "PCT/EP2025/069885", "pct/cn2024/105525", "IB/PCT/US2024/123456"])
    assert.equal(ReviewInferences.validPCT(number), true);
  for (const number of ["EP2025069885", "WO2024116111", "2430369-5"])
    assert.equal(ReviewInferences.validPCT(number), false);
});

test("untranslated form values require English review without rejecting accented names", () => {
  assert.equal(ReviewInferences.needsEnglish("用于无线通信的方法和装置"), true);
  assert.equal(ReviewInferences.needsEnglish("METHOD AND APPARATUS FOR WIRELESS COMMUNICATION"), false);
  assert.equal(ReviewInferences.needsEnglish("François Müller"), false);
  assert.equal(ReviewInferences.needsEnglish("α receptor"), false);
});

test("missing publication details leave status unconfirmed and require review", () => {
  for (const blank of ["", "-", "–", "—"]) {
    const review = ReviewInferences.publication({international_publication_no: blank, publication_date: blank});
    assert.equal(review.status, "unknown");
    assert.deepEqual(review.missing, ["international_publication_no", "publication_date"]);
    assert.match(review.note, /RO\/101 does not establish/);
    assert.match(review.note, /Publication status not confirmed/);
  }
});

test("explicit publication selections persist and published missing fields stay flagged", () => {
  let review = ReviewInferences.publication({pct_publication_status: "published"});
  assert.equal(review.status, "published");
  assert.equal(review.missing.length, 2);
  assert.match(review.note, /WO publication number/);
  review = ReviewInferences.publication({pct_publication_status: "unpublished"});
  assert.equal(review.status, "unpublished");
  assert.deepEqual(review.missing, []);
  assert.equal(review.note, "");
  for (const fields of [{publication_date: "20/11/2025"}, {international_publication_no: "WO2025239496"}]) {
    review = ReviewInferences.publication(fields);
    assert.equal(review.status, "published");
    assert.equal(review.missing.length, 1);
    assert.ok(review.note);
    assert.equal(ReviewInferences.publication({...fields, pct_publication_status: "unknown"}).status, "unknown");
    assert.equal(ReviewInferences.publication({...fields, pct_publication_status: "unpublished"}).conflict, true);
  }
  review = ReviewInferences.publication({publication_date: "20/11/2025", international_publication_no: "WO2025239496"});
  assert.equal(review.status, "published");
  assert.equal(review.note, "");
});
