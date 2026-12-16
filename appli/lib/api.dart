import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';
import 'package:http/http.dart' as http;
import 'package:http/io_client.dart';
import 'package:shared_preferences/shared_preferences.dart';

/// Lien de la boîte de réception d'une autorité : https://ADRESSE:8090/a/#t=JETON&fp=EMPREINTE
///
/// - le jeton est après le « # » : il n'apparaît jamais dans l'adresse demandée au serveur, il est envoyé dans l'en-tête
///   X-Inbox-Token ;
/// - fp est l'empreinte SHA-256 du certificat du serveur. Le certificat est créé par NiifYéén sur le poste (aucune
///   autorité de certification) : l'application n'accepte la connexion chiffrée que si l'empreinte correspond.
/// Les anciens liens http://ADRESSE:8090/a/JETON restent lisibles.
class InboxLink {
  final Uri base;
  final String token;
  final String? fingerprint;
  const InboxLink(this.base, this.token, [this.fingerprint]);

  static final _hex64 = RegExp(r'^[0-9a-f]{64}$');

  /// Accepte le lien complet copié depuis la page « Autorités » de NiifYéén.
  static InboxLink? parse(String raw) {
    final uri = Uri.tryParse(raw.trim());
    if (uri == null || !uri.hasAuthority || uri.host.isEmpty) return null;
    if (uri.scheme != 'http' && uri.scheme != 'https') return null;
    final segs = uri.pathSegments.where((s) => s.isNotEmpty).toList();
    final i = segs.indexOf('a');
    if (i < 0) return null;
    String? token;
    String? fp;
    if (uri.fragment.isNotEmpty) {
      final params = Uri.splitQueryString(uri.fragment);
      token = params['t'];
      fp = params['fp']?.toLowerCase();
    }
    if ((token == null || token.isEmpty) && i + 1 < segs.length) token = segs[i + 1];
    if (token == null || token.isEmpty) return null;
    if (fp != null && !_hex64.hasMatch(fp)) return null;
    if (uri.scheme == 'https' && fp == null) return null; // sans empreinte, impossible de vérifier le serveur
    final base = Uri(scheme: uri.scheme, host: uri.host, port: uri.hasPort ? uri.port : null);
    return InboxLink(base, token, uri.scheme == 'https' ? fp : null);
  }

  bool get encrypted => base.scheme == 'https';
  Uri api(String path) => base.replace(path: '/api/$path');
  Map<String, String> get headers => {'X-Inbox-Token': token};
  String get stored =>
      '${base.replace(path: '/a/')}#t=$token${fingerprint != null ? '&fp=$fingerprint' : ''}';
}

/// Client HTTP qui n'accepte que le certificat dont l'empreinte figure dans le lien (épinglage).
http.Client pinnedClient(InboxLink link) {
  if (!link.encrypted) return http.Client();
  final io = HttpClient()
    ..connectionTimeout = const Duration(seconds: 5)
    // Appelé seulement quand le certificat n'est pas reconnu par le système, ce qui est toujours le cas ici :
    // on l'accepte uniquement si son empreinte est exactement celle du lien.
    ..badCertificateCallback = (X509Certificate cert, String host, int port) =>
        link.fingerprint != null && sha256.convert(cert.der).toString() == link.fingerprint;
  return IOClient(io);
}

class Alert {
  final int id;
  final DateTime? createdAt;
  final String target;
  final String camera;
  final String place;
  final String message;
  final bool acknowledged;
  final List<String> photos;

  const Alert({
    required this.id,
    required this.createdAt,
    required this.target,
    required this.camera,
    required this.place,
    required this.message,
    required this.acknowledged,
    required this.photos,
  });

  factory Alert.fromJson(Map<String, dynamic> j) => Alert(
        id: (j['id'] as num).toInt(),
        createdAt: DateTime.tryParse((j['created_at'] ?? '').toString())?.toLocal(),
        target: (j['target_label'] ?? '').toString(),
        camera: (j['camera_label'] ?? j['camera_id'] ?? '').toString(),
        place: (j['camera_place'] ?? '').toString(),
        message: (j['message'] ?? '').toString(),
        acknowledged: j['acknowledged'] == true,
        photos: ((j['photos'] as List?) ?? const []).map((e) => e.toString()).toList(),
      );
}

class InboxData {
  final String authority;
  final String service;
  final List<Alert> alerts;
  const InboxData(this.authority, this.service, this.alerts);
}

class InboxApi {
  final InboxLink link;
  const InboxApi(this.link);

  // Un seul client par lien (le service d'arrière-plan interroge toutes les 3 secondes).
  static final Map<String, http.Client> _clients = {};
  static final Map<String, Future<Uint8List?>> _photos = {};

  http.Client get _client => _clients.putIfAbsent(link.stored, () => pinnedClient(link));

  static const _timeout = Duration(seconds: 5);

  Future<InboxData> fetch() async {
    final res = await _client.get(link.api('messages'), headers: link.headers).timeout(_timeout);
    if (res.statusCode != 200) throw Exception('HTTP ${res.statusCode}');
    final j = jsonDecode(utf8.decode(res.bodyBytes)) as Map<String, dynamic>;
    final alerts = ((j['messages'] as List?) ?? const [])
        .map((e) => Alert.fromJson(e as Map<String, dynamic>))
        .toList();
    return InboxData((j['authority'] ?? '').toString(), (j['service'] ?? '').toString(), alerts);
  }

  Future<bool> deleteAlert(int id) async {
    final res = await _client.delete(link.api('messages/$id'), headers: link.headers).timeout(_timeout);
    return res.statusCode == 200;
  }

  Future<bool> deleteAll() async {
    final res = await _client.delete(link.api('messages'), headers: link.headers).timeout(_timeout);
    return res.statusCode == 200;
  }

  /// Photo d'une alerte (chargée avec le jeton dans l'en-tête), gardée en mémoire le temps de la session.
  Future<Uint8List?> photo(int id, int index) {
    final key = '${link.stored}|$id|$index';
    return _photos.putIfAbsent(key, () async {
      try {
        final res = await _client.get(link.api('photo/$id/$index'), headers: link.headers)
            .timeout(const Duration(seconds: 8));
        if (res.statusCode == 200) return res.bodyBytes;
      } catch (_) {}
      _photos.remove(key); // échec : on réessaiera au prochain affichage
      return null;
    });
  }

  Future<bool> acknowledge(int id) async {
    final res = await _client.post(link.api('ack/$id'), headers: link.headers).timeout(_timeout);
    return res.statusCode == 200;
  }
}

/// Stockage local (le lien est un secret : il ne quitte pas le téléphone).
class Store {
  static const _linkKey = 'inbox_link';
  static const _lastKey = 'last_notified_id';

  static Future<InboxLink?> loadLink() async {
    final p = await SharedPreferences.getInstance();
    await p.reload();
    final raw = p.getString(_linkKey);
    return raw == null ? null : InboxLink.parse(raw);
  }

  static Future<void> saveLink(InboxLink link) async {
    final p = await SharedPreferences.getInstance();
    await p.setString(_linkKey, link.stored);
    await p.remove(_lastKey); // nouveau lien : on repart de l'état actuel, sans notifier l'ancien
  }

  static Future<void> clearLink() async {
    final p = await SharedPreferences.getInstance();
    await p.remove(_linkKey);
    await p.remove(_lastKey);
  }

  static Future<int?> loadLastNotified() async {
    final p = await SharedPreferences.getInstance();
    await p.reload();
    return p.getInt(_lastKey);
  }

  static Future<void> saveLastNotified(int id) async {
    final p = await SharedPreferences.getInstance();
    await p.setInt(_lastKey, id);
  }
}

String formatTime(DateTime? t) {
  if (t == null) return '';
  String two(int n) => n.toString().padLeft(2, '0');
  return '${two(t.hour)}:${two(t.minute)}:${two(t.second)} · ${two(t.day)}/${two(t.month)}';
}
