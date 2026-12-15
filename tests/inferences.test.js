import test from "node:test";
import assert from "node:assert/strict";
import { ReviewInferences } from "../public/inferences.js";
const { suggest, addressCountry } = ReviewInferences;

test("missing inventor fields are labelled suggestions, with the source left intact", () => {
  const source = { address: "Bengaluru, India", nationality: "", country_of_residence: "" };
  const result = suggest(source);
  assert.equal(result.nationality, "India");
  assert.equal(result.country_of_residence, "India");
  assert.deepEqual(Object.keys(result._inferred), ["nationality", "country_of_residence"]);
  assert.equal(source.nationality, "");
});

test("explicit details override the address and unrelated reasons survive", () => {
  const result = suggest({ nationality: "IN", address: "Plano, Texas 75093, United States of America",
    _inferred: { name: "Name on another page" } });
  assert.equal(result.nationality, "IN");
  assert.equal(result.country_of_residence, "United States of America");
  assert.deepEqual(Object.keys(result._inferred), ["name", "country_of_residence"]);
});

test("ambiguous or absent address endings do not supply a country", () => {
  for (const value of [undefined, "", "California, CA", "10 India Road", "City, IN", "Plano, TX 75093"])
    assert.equal(addressCountry(value), "");
  assert.equal(addressCountry("Plano, U.S.A."), "United States of America");
  assert.equal(addressCountry("Tokyo\nJapan"), "Japan");
});
