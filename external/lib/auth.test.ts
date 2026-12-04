import assert from "node:assert/strict";
import { test } from "node:test";
import { basicPassword, isAuthorized, safeEqual } from "./auth.ts";

const basic = (s: string) => "Basic " + Buffer.from(s).toString("base64");

test("토큰이 없으면 열려 있다", () => assert.equal(isAuthorized(null, undefined), true));

test("Basic 인증: 비밀번호가 토큰과 같아야 한다", () => {
  assert.equal(isAuthorized(null, "t0ken"), false);
  assert.equal(isAuthorized(basic("any:t0ken"), "t0ken"), true);
  assert.equal(isAuthorized(basic("any:wrong"), "t0ken"), false);
  assert.equal(isAuthorized(basic("a:b:t0ken"), "t0ken"), false);
  assert.equal(isAuthorized("Basic !!!", "t0ken"), false);
  assert.equal(basicPassword(basic("u:비밀:번호")), "비밀:번호");
  assert.equal(isAuthorized(basic("u:비밀"), "비밀"), true);
});

test("safeEqual", () => {
  assert.equal(safeEqual("abc", "abc"), true);
  assert.equal(safeEqual("abc", "abd"), false);
  assert.equal(safeEqual("abc", "abcd"), false);
});
