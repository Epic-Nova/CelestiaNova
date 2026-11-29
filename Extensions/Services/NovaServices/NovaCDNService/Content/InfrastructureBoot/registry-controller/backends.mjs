import { createHash, randomUUID } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { copyFile, link, mkdir, realpath, rm, rmdir } from 'node:fs/promises';
import { join } from 'node:path';
import { GetObjectCommand, HeadBucketCommand, PutObjectCommand, S3Client } from '@aws-sdk/client-s3';
import { getSignedUrl } from '@aws-sdk/s3-request-presigner';

export const digestPattern = /^[a-f0-9]{64}$/;
export const maximumBytes = 128 * 1024 * 1024;

export async function verifyStream(stream, expected) {
  let size = 0;
  const hash = createHash('sha256');
  for await (const chunk of stream) {
    size += chunk.length;
    if (size > expected.size) throw new Error('artifact_size_mismatch');
    hash.update(chunk);
  }
  if (size !== expected.size || hash.digest('hex') !== expected.digest) throw new Error('artifact_integrity_mismatch');
}

export async function directoryBackend(path) {
  const root = await realpath(path);
  return {
    async put(source, artifact) {
      if (!digestPattern.test(artifact.digest)) throw new Error('invalid_digest');
      const target = join(root, artifact.digest);
      const pending = join(root, '.upload-' + randomUUID());
      await mkdir(pending, { mode: 0o700 });
      try {
        const temporary = join(pending, 'archive');
        await copyFile(source, temporary);
        await verifyStream(createReadStream(temporary), artifact);
        try { await link(temporary, target); }
        catch (error) { if (error.code !== 'EEXIST') throw error; }
        await verifyStream(createReadStream(target), artifact);
      } finally {
        await rm(join(pending, 'archive'), { force: true });
        await rmdir(pending);
      }
    },
  };
}

export function s3Backend({ region, bucket, prefix }, credentials, endpoint) {
  const client = new S3Client({
    region, credentials, ...(endpoint ? { endpoint, forcePathStyle: true } : {}),
    requestChecksumCalculation: 'WHEN_REQUIRED', responseChecksumValidation: 'WHEN_REQUIRED',
  });
  const objectKey = digest => {
    if (!digestPattern.test(digest)) throw new Error('invalid_digest');
    return prefix ? prefix + '/' + digest : digest;
  };
  const read = artifact => new GetObjectCommand({ Bucket: bucket, Key: objectKey(artifact.digest) });
  return {
    async probe() { await client.send(new HeadBucketCommand({ Bucket: bucket }), { abortSignal: AbortSignal.timeout(8000) }); },
    async put(source, artifact) {
      await verifyStream(createReadStream(source), artifact);
      const stream = createReadStream(source);
      try {
        await client.send(new PutObjectCommand({ Bucket: bucket, Key: objectKey(artifact.digest), Body: stream,
          ContentLength: artifact.size, IfNoneMatch: '*',
          ChecksumSHA256: Buffer.from(artifact.digest, 'hex').toString('base64'),
        }), { abortSignal: AbortSignal.timeout(180000) });
      } catch (error) {
        if (error.$metadata?.httpStatusCode !== 412) throw error;
      } finally { stream.destroy(); }
      const existing = await client.send(read(artifact), { abortSignal: AbortSignal.timeout(180000) });
      try { await verifyStream(existing.Body, artifact); }
      finally { existing.Body.destroy?.(); }
    },
    url(artifact) { return getSignedUrl(client, read(artifact), { expiresIn: 60 }); },
    close() { client.destroy(); },
  };
}
