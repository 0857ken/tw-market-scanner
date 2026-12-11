// Local candidate only. Deploying requires the separate R4-C review.
const rootPaths = new Set(["/", "/index.html"]);
const responseHeaders = {"Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff",
  "Referrer-Policy":"no-referrer","X-Frame-Options":"DENY"};

function deny(code) {
  return new Response(null, {status:code,headers:responseHeaders});
}
function bytes(segment) {
  if (!/^[A-Za-z0-9_-]+$/.test(segment)) throw new Error("JWT encoding");
  return Uint8Array.from(atob(segment.replaceAll("-","+").replaceAll("_","/")),c=>c.charCodeAt(0));
}
function decode(segment) {
  return JSON.parse(new TextDecoder("utf-8",{fatal:true}).decode(bytes(segment)));
}

export async function identity(request, env, fetchKeys=fetch, now=Date.now()/1000) {
  const team=env.ACCESS_TEAM_HOST, audience=env.ACCESS_AUDIENCE;
  if (!/^[a-z0-9][a-z0-9-]{0,62}\.cloudflareaccess\.com$/.test(team??"") ||
      !/^[a-f0-9]{64}$/.test(audience??"")) return false;
  const token=request.headers.get("Cf-Access-Jwt-Assertion");
  if(!token||token.length>8192) return false;
  try {
    const parts=token.split(".");
    if(parts.length!==3) return false;
    const [header,claim]=parts.slice(0,2).map(decode);
    const issuer="https://"+team;
    const audienceOk=typeof claim.aud==="string"?claim.aud===audience:
      Array.isArray(claim.aud)&&claim.aud.includes(audience);
    if (header.alg!=="RS256"||typeof header.kid!=="string"||!header.kid||claim.iss!==issuer||
        !audienceOk||!Number.isFinite(claim.exp)||claim.exp<=now||
        (claim.nbf!=null&&(!Number.isFinite(claim.nbf)||claim.nbf>now))||
        typeof claim.sub!=="string"||!claim.sub||typeof claim.email!=="string"||
        !env.ACCESS_ALLOWED_EMAILS?.split(",").map(v=>v.trim().toLowerCase()).includes(claim.email.toLowerCase()))
      return false;
    const jwks=await fetchKeys(issuer+"/cdn-cgi/access/certs",{redirect:"error",signal:AbortSignal.timeout(3500)});
    if(!jwks.ok) return false;
    const {keys}=await jwks.json();
    const matched=keys.filter(k=>k.kid===header.kid&&k.kty==="RSA"&&(!k.alg||k.alg==="RS256"));
    if(matched.length!==1) return false;
    const alg={name:"RSASSA-PKCS1-v1_5",hash:"SHA-256"};
    const key=await crypto.subtle.importKey("jwk",matched[0],alg,false,["verify"]);
    return await crypto.subtle.verify(alg,key,bytes(parts[2]),new TextEncoder().encode(parts.slice(0,2).join(".")));
  } catch {
    return false;
  }
}

export async function serve(request, env, fetchKeys) {
  // Apply the identity gate even to unknown paths, HEAD, Range, and conditional requests.
  if(!await identity(request,env,fetchKeys)) return deny(403);
  const url=new URL(request.url);
  if(!rootPaths.has(url.pathname)||url.search) return deny(404);
  if(!["GET","HEAD"].includes(request.method)) return deny(405);
  if (!env.ASSETS) return deny(503);
  const assetUrl=new URL("/index.html",url);
  const upstream=await env.ASSETS.fetch(new Request(assetUrl,{method:request.method}));
  if(!upstream.ok) return deny(503);
  // No transport cookies or cache validators copied from the asset origin.
  return new Response(request.method==="HEAD"?null:upstream.body,{status:200,headers:{
    ...responseHeaders,"Content-Type":"text/html; charset=utf-8"}});
}
export default {fetch(request,env){return serve(request,env);}};
