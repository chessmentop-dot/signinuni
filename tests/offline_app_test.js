/* تست آفلاین‌اپ: استخراج sha256Hex/canonicalJson از HTML و مقایسه با مرجع.
 * اجرا: node tests/offline_app_test.js
 */
const fs = require("fs");
const crypto = require("crypto");
const path = require("path");

const html = fs.readFileSync(
  path.join(__dirname, "..", "offline", "barcode-validator.html"), "utf8");

function grab(re) {
  const m = html.match(re);
  if (!m) throw new Error("function not found in HTML: " + re);
  eval(m[0]); // تعریف تابع در همین اسکوپ
  const name = m[0].match(/function\s+([A-Za-z0-9_]+)/)[1];
  return eval(name);
}
const utf8Bytes = grab(/function utf8Bytes\([^)]*\) \{[\s\S]*?\n\}\n/);
const sha256Hex = grab(/function sha256Hex\([^)]*\) \{[\s\S]*?\n\}\n/);
const canonicalJson = grab(/function canonicalJson\([^)]*\) \{[\s\S]*?\n\}\n/);

let failures = 0;
function check(name, cond, extra = "") {
  console.log(`[${cond ? "PASS" : "FAIL"}] ${name}` + (cond ? "" : " — " + extra));
  if (!cond) failures++;
}

// بردارهای استاندارد sha256
check("sha256('abc')", sha256Hex("abc") === crypto.createHash("sha256").update("abc").digest("hex"));
check("sha256('')", sha256Hex("") === crypto.createHash("sha256").update("").digest("hex"));
const token = "Ab1_-zZ0O" + "3q8tXv2mN5kR7pW9yB1cD4fG6hJ8lL0-";
check("sha256(urlsafe token 64ch)",
  sha256Hex(token) === crypto.createHash("sha256").update(token, "utf8").digest("hex"),
  sha256Hex(token));

// سازگاری canonicalJson با خروجی python: json.dumps(tickets, sort_keys=True, ensure_ascii=False, separators=(',',':'))
const tickets = [
  { h: "aa".repeat(32), c: "TKT-000001", s: "issued", u: "", r: "RG-AB2C3DEF", n: "علی رضایی" },
  { h: "bb".repeat(32), c: "TKT-000002", s: "used", u: "2026-12-12T08:30:00", r: "RG-X2Y3Z4W5", n: "مریم" },
];
const expected =
  '[{"c":"TKT-000001","h":"' + "aa".repeat(32) + '","n":"علی رضایی","r":"RG-AB2C3DEF","s":"issued","u":""},' +
  '{"c":"TKT-000002","h":"' + "bb".repeat(32) + '","n":"مریم","r":"RG-X2Y3Z4W5","s":"used","u":"2026-12-12T08:30:00"}]';
const got = canonicalJson(tickets);
check("canonicalJson matches python json.dumps", got === expected, got.slice(0, 120));

const expectedHash = crypto.createHash("sha256").update(expected, "utf8").digest("hex");
check("serverChecksum over tickets", sha256Hex(got) === expectedHash);

// وجود CSP و نبود منابع خارجی در HTML آفلاین
check("CSP meta present", html.includes("Content-Security-Policy"));
check("no external resources", !/src="http|href="http/.test(html));
check("no network calls", !/fetch\(|XMLHttpRequest/.test(html));

console.log(failures ? `FAILURES: ${failures}` : "OFFLINE APP TEST: ALL OK");
process.exit(failures ? 1 : 0);
