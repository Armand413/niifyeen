import 'package:flutter_test/flutter_test.dart';

import 'package:appli/api.dart';

void main() {
  const fp = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa';

  test('lien chiffré : jeton après le #, empreinte du certificat', () {
    final l = InboxLink.parse('https://192.168.1.20:8090/a/#t=abc123&fp=$fp');
    expect(l, isNotNull);
    expect(l!.token, 'abc123');
    expect(l.fingerprint, fp);
    expect(l.encrypted, isTrue);
    expect(l.api('messages').toString(), 'https://192.168.1.20:8090/api/messages');
    expect(l.headers, {'X-Inbox-Token': 'abc123'});
    expect(l.stored, 'https://192.168.1.20:8090/a/#t=abc123&fp=$fp');
    expect(InboxLink.parse(l.stored)!.fingerprint, fp);
  });

  test('empreinte en majuscules acceptée', () {
    final l = InboxLink.parse('https://10.0.0.5:8090/a/#t=xyz&fp=${fp.toUpperCase()}');
    expect(l?.fingerprint, fp);
  });

  test('ancien lien (jeton dans l’adresse) encore lisible', () {
    final l = InboxLink.parse('  http://10.0.0.5:8090/a/xyz/ ');
    expect(l?.token, 'xyz');
    expect(l?.encrypted, isFalse);
    expect(l?.api('messages').toString(), 'http://10.0.0.5:8090/api/messages');
  });

  test('liens invalides', () {
    expect(InboxLink.parse(''), isNull);
    expect(InboxLink.parse('192.168.1.20:8090/a/abc'), isNull);
    expect(InboxLink.parse('http://192.168.1.20:8090/'), isNull);
    expect(InboxLink.parse('ftp://192.168.1.20/a/abc'), isNull);
    expect(InboxLink.parse('https://192.168.1.20:8090/a/#t=abc'), isNull); // HTTPS sans empreinte
    expect(InboxLink.parse('https://192.168.1.20:8090/a/#t=abc&fp=1234'), isNull); // empreinte mal formée
    expect(InboxLink.parse('https://192.168.1.20:8090/a/#fp=$fp'), isNull); // pas de jeton
  });

  test('alerte depuis le JSON du serveur', () {
    final a = Alert.fromJson({
      'id': 7,
      'created_at': '2026-11-12T14:00:00Z',
      'target_label': 'faisal',
      'camera_label': 'Entrée',
      'camera_place': 'Hall',
      'message': 'Cible : faisal',
      'acknowledged': false,
      'photos': ['Gros plan de la cible', 'Image de la caméra'],
    });
    expect(a.id, 7);
    expect(a.photos.length, 2);
    expect(a.acknowledged, false);
  });
}
