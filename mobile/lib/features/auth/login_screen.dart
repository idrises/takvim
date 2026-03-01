import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'auth_controller.dart';

class LoginScreen extends ConsumerStatefulWidget {
  const LoginScreen({super.key});

  @override
  ConsumerState<LoginScreen> createState() => _LoginScreenState();
}

class _LoginScreenState extends ConsumerState<LoginScreen> {
  final _email = TextEditingController();
  final _password = TextEditingController();
  bool _rememberedCredentialsLoaded = false;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      _loadRememberedCredentials();
    });
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (!_rememberedCredentialsLoaded) {
      _loadRememberedCredentials();
    }
  }

  @override
  void dispose() {
    _email.dispose();
    _password.dispose();
    super.dispose();
  }

  Future<void> _loadRememberedCredentials() async {
    if (_rememberedCredentialsLoaded) {
      return;
    }
    _rememberedCredentialsLoaded = true;
    final storage = ref.read(authStorageProvider);
    final saved = await storage.readRememberedCredentials();
    if (!mounted || saved == null) {
      return;
    }
    if (_email.text.trim().isEmpty) {
      _email.text = saved.email;
    }
    if (_password.text.isEmpty) {
      _password.text = saved.password;
    }
  }

  @override
  Widget build(BuildContext context) {
    final authState = ref.watch(authControllerProvider);

    return Scaffold(
      appBar: AppBar(title: const Text('Klinik Giriş')),
      body: Padding(
        padding: const EdgeInsets.all(16),
        child: AutofillGroup(
          child: Column(
            children: [
              TextField(
                controller: _email,
                decoration: const InputDecoration(labelText: 'Email'),
                keyboardType: TextInputType.emailAddress,
                textCapitalization: TextCapitalization.none,
                autocorrect: false,
                enableSuggestions: false,
                autofillHints: const [
                  AutofillHints.username,
                  AutofillHints.email,
                ],
              ),
              const SizedBox(height: 12),
              TextField(
                controller: _password,
                decoration: const InputDecoration(labelText: 'Şifre'),
                obscureText: true,
                autofillHints: const [AutofillHints.password],
              ),
              const SizedBox(height: 16),
              SizedBox(
                width: double.infinity,
                child: ElevatedButton(
                  onPressed: authState.isLoading
                      ? null
                      : () async {
                          await ref
                              .read(authControllerProvider.notifier)
                              .login(
                                _email.text.trim().toLowerCase(),
                                _password.text,
                              );
                          final next = ref.read(authControllerProvider);
                          if (next.isAuthenticated) {
                            TextInput.finishAutofillContext(shouldSave: true);
                          }
                        },
                  child: authState.isLoading
                      ? const CircularProgressIndicator()
                      : const Text('Giriş Yap'),
                ),
              ),
              if (authState.error != null)
                Padding(
                  padding: const EdgeInsets.only(top: 8),
                  child: Text(
                    authState.error!,
                    style: const TextStyle(color: Colors.red),
                  ),
                ),
            ],
          ),
        ),
      ),
    );
  }
}
