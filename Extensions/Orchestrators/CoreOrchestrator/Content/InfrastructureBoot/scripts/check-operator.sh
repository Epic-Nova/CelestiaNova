#!/bin/bash
# Non-interactive probe. No approval or token exchange. Never print codes or bodies.
set -eu
docker exec -i cn-owner-network-portal node - <<'JS'
const {randomBytes,createHash}=require('node:crypto');
async function check(){
  const target=process.env.EPIC_NOVA_CONTROL_ORIGIN;
  if(!target || target!==process.env.EPIC_NOVA_NOVA_ID_AUTH_ORIGIN ||
     !target.startsWith('https://') || new URL(target).origin!==target) {
    throw Error('origin');
  }
  const callback=new URL(process.env.EPIC_NOVA_NOVA_ID_REDIRECT_URI);
  const challenge=createHash('sha256').update(randomBytes(32).toString('base64url')).digest('base64url');
  const reply=await fetch(target+'/api/v1/native-login/device-authorization',{
    method:'POST',redirect:'error',signal:AbortSignal.timeout(10000),
    headers:{Accept:'application/json','Content-Type':'application/json'},
    body:JSON.stringify({client_id:'celestia-native',code_challenge_method:'S256',code_challenge:challenge})
  });
  console.log('Operator authorization HTTP',reply.status);
  if(reply.status!==200) {process.exitCode=1;return;}
  const data=await reply.json();
  if(data.verification_uri!==callback.origin+'/network/device/') {
    console.error('Verification URL mismatch. Check NATIVE_DEVICE_VERIFICATION_URI in Auth API.');
    process.exitCode=1;return;
  }
  if(!/^[A-HJ-NP-Z2-9]{5}-[A-HJ-NP-Z2-9]{5}$/.test(data.user_code) ||
     !/^[A-Za-z0-9_-]{43}$/.test(data.device_code) ||
     !Number.isSafeInteger(data.expires_in) || data.expires_in<1 || data.expires_in>600 ||
     !Number.isSafeInteger(data.interval) || data.interval<5 || data.interval>Math.min(60,data.expires_in)){
    console.error('Unexpected device authorization response.');process.exitCode=1;return;
  }
  console.log('Operator challenge and verification URL valid.');
}
check().catch(()=>{console.error('Check portal origins, TLS and Auth API connectivity.');process.exitCode=1});
JS
