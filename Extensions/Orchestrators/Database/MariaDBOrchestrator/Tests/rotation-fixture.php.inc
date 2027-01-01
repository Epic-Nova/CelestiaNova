// PHP -r test fixture with intentionally opaque inner credentials.
require 'vendor/autoload.php';
$db = new PDO('sqlite:'.getenv('FIXTURE_DB'));
$original = new Illuminate\Encryption\Encrypter(str_repeat('A', 32), 'AES-256-CBC');
$candidate = new Illuminate\Encryption\Encrypter(str_repeat('B', 32), 'AES-256-CBC');
$inner = [1 => "2fa\0\xffopaque\n", 2 => "vpn\x00\x80\r\n"];
if ($argv[1] === 'seed') {
    $db->exec(<<<'SQL'
CREATE TABLE AttachedData (AttachedDataIdentifier TEXT PRIMARY KEY, AttachedDataType TEXT, AttachedOn TEXT, AttachedData TEXT, UpdatedAt TEXT);
CREATE TABLE TemporarilyAttachedData (TemporarilyAttachedDataIdentifier TEXT PRIMARY KEY, AttachedDataType TEXT, AttachedOn TEXT, TemporarilyAttachedData TEXT, ExpiresAt TEXT);
CREATE TABLE HostedProviderCredentialInvocations (InvocationDigest TEXT PRIMARY KEY, EncryptedReplacement TEXT);
CREATE TABLE AttachedAuthenticationProviders (ProviderData TEXT);
CREATE TABLE OwnerReservations (CodeMac TEXT, ExpiresAt INTEGER, ClaimedAt INTEGER);
CREATE TABLE NativeDeviceGrants (UserCodeHash TEXT, State TEXT, ExpiresAt TEXT);
CREATE TABLE jobs (queue TEXT);
CREATE TABLE failed_jobs (queue TEXT);
SQL);
    $insert = $db->prepare("INSERT INTO AttachedData VALUES (?, ?, 'Account', ?, 'fixed')");
    $insert->execute([1, 'auth.credential.providers-v1', $original->encryptString($inner[1])]);
    $insert->execute([2, 'auth.credential.vpn-profile-v1', $original->encryptString($inner[2])]);
} elseif ($argv[1] === 'partial') {
    $db->prepare("UPDATE AttachedData SET AttachedData = ? WHERE AttachedDataIdentifier = '1'")
        ->execute([$candidate->encryptString($inner[1])]);
} else {
    $cipher = $argv[1] === 'check-old' ? $original : $candidate;
    $rows = $db->query('SELECT * FROM AttachedData ORDER BY AttachedDataIdentifier')->fetchAll();
    if (count($rows) !== 2) {
        exit(1);
    }
    foreach ($rows as $row) {
        if ($row['UpdatedAt'] !== 'fixed'
            || $cipher->decryptString($row['AttachedData']) !== $inner[$row['AttachedDataIdentifier']]) {
            exit(1);
        }
    }
}
