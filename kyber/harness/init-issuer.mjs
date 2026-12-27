import { generateKeyPairSync, createPublicKey, createPrivateKey } from 'node:crypto';
import { mkdirSync, existsSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

// Local development only. Never replace an existing issuer.
export function initIssuer(dir) {
  const file = join(dir,'.dev-issuer.jwk');
  const keys = join(dir,'issuer','public.jwks');
  const options = {mode:0o600,flag:'wx'};
  mkdirSync(join(dir,'issuer'),{recursive:true});
  if (!existsSync(file)) {
    if (existsSync(keys)) throw new Error('Already configured with a public issuer');
    const {privateKey} = generateKeyPairSync('ed25519');
    writeFileSync(file,JSON.stringify(privateKey.export({format:'jwk'})),options);
  }
  const privateKey = createPrivateKey({key:JSON.parse(readFileSync(file)),format:'jwk'});
  const key = createPublicKey(privateKey).export({format:'jwk'});
  if (!existsSync(keys)) {
    writeFileSync(keys,JSON.stringify({keys:[{...key,kid:'local',alg:'EdDSA'}]}),options);
  } else if (!JSON.parse(readFileSync(keys)).keys.some(k=>k.kid === 'local' && k.x === key.x)) {
    throw new Error('The local signing key does not match the configured issuer');
  }
}

if (import.meta.main) initIssuer(process.cwd());
