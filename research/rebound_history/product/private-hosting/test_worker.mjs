import {test} from "node:test";
import assert from "node:assert/strict";
import {serve} from "./worker.mjs";
const alg={name:"RSASSA-PKCS1-v1_5",modulusLength:2048,publicExponent:new Uint8Array([1,0,1]),hash:"SHA-256"};
const keys=await crypto.subtle.generateKey(alg,true,["sign","verify"]);
const jwk={...await crypto.subtle.exportKey("jwk",keys.publicKey),kid:"fixture"};
const env={ACCESS_TEAM_HOST:"example.cloudflareaccess.com",ACCESS_AUDIENCE:"a".repeat(64),
  ACCESS_ALLOWED_EMAILS:"owner@example.invalid"};
const b64=x=>Buffer.from(x).toString("base64url");
async function token(override={},head={}) {
  const claim={iss:"https://"+env.ACCESS_TEAM_HOST,aud:[env.ACCESS_AUDIENCE],sub:"test",
    email:"owner@example.invalid",exp:Date.now()/1000+60,...override};
  const prefix=b64(JSON.stringify({alg:"RS256",kid:"fixture",...head}))+"."+b64(JSON.stringify(claim));
  const signed=await crypto.subtle.sign(alg,keys.privateKey,Buffer.from(prefix));
  return prefix+"."+b64(signed);
}
const jwks=async()=>Response.json({keys:[jwk]});
function request(path="/",jwt,method="GET",headers={}) {
  return new Request("https://example.invalid"+path,{method,
    headers:{...headers,...jwt?{"Cf-Access-Jwt-Assertion":jwt}:{}}});
}
test("anonymous HTML, JSON, assets, old/preview URLs and HTTP variants all deny",async()=>{
  const paths=["/","/index.html","/data.json","/favicon.ico","/style.css","/script.js","/v/old","/preview","/?version=old"];
  for(const path of paths) for(const method of ["GET","HEAD"]) {
    const r=await serve(request(path,null,method,{Range:"bytes=0-10","If-None-Match":"x"}),env,jwks);
    assert.equal(r.status,403);
    assert.equal(await r.text(),"");
  }
});
test("identity checks issuer, audience, expiry, algorithm, claims and signature",async()=>{
  const candidates=[await token({aud:["bad"]}),await token({iss:"https://bad.invalid"}),
    await token({exp:0}),await token({email:"unauthorized@example.invalid"}),await token({nbf:Date.now()/1000+600}),
    await token({}, {alg:"none"}),await token({}, {kid:"unknown"})];
  const good=await token();
  const [a,b,c]=good.split(".");
  candidates.push([a,b,(c[0]==="X"?"Y":"X")+c.slice(1)].join("."));
  for(const candidate of candidates) assert.equal((await serve(request("/",candidate),env,jwks)).status,403);
  assert.equal((await serve(request("/",good),{},jwks)).status,403);
  assert.equal((await serve(request("/",good),env,async()=>{throw Error("offline");})).status,403);
});
test("authorized HTML only, with private/no-store and guarded HEAD",async()=>{
  const jwt=await token();
  const active={...env,ASSETS:{fetch:async r=>{
    assert.equal(new URL(r.url).pathname,"/index.html");
    assert.equal(r.headers.has("Range"),false);
    return new Response("synthetic fixture");
  }}};
  const r=await serve(request("/",jwt,"GET",{Range:"bytes=0-5"}),active,jwks);
  assert.equal(r.status,200); assert.equal(await r.text(),"synthetic fixture");
  assert.equal(r.headers.get("Cache-Control"),"private, no-store");
  assert.equal(await (await serve(request("/index.html",jwt,"HEAD"),active,jwks)).text(),"");
  assert.equal((await serve(request("/raw/receipt.json",jwt),active,jwks)).status,404);
  assert.equal((await serve(request("/",jwt,"POST"),active,jwks)).status,405);
});
