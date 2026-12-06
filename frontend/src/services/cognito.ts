import { APP_CONFIG } from "../config";

const TOKEN_STORAGE_KEY = "concert_auth_session";

export interface AuthSession {
  email: string;
  idToken: string;
  accessToken: string;
  refreshToken?: string;
}

async function cognitoRequest<T>(target: string, body: Record<string, unknown>): Promise<T> {
  const endpoint = `https://cognito-idp.${APP_CONFIG.awsRegion}.amazonaws.com/`;
  const response = await fetch(endpoint, {
    method: "POST",
    headers: {
      "Content-Type": "application/x-amz-json-1.1",
      "X-Amz-Target": `AWSCognitoIdentityProviderService.${target}`,
    },
    body: JSON.stringify(body),
  });

  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const message = data.message || data.Message || "Authentication request failed";
    throw new Error(message);
  }
  return data as T;
}

export async function signUp(email: string, password: string): Promise<void> {
  await cognitoRequest("SignUp", {
    ClientId: APP_CONFIG.cognitoClientId,
    Username: email,
    Password: password,
    UserAttributes: [{ Name: "email", Value: email }],
  });
}

export async function confirmSignUp(email: string, code: string): Promise<void> {
  await cognitoRequest("ConfirmSignUp", {
    ClientId: APP_CONFIG.cognitoClientId,
    Username: email,
    ConfirmationCode: code,
  });
}

export async function signIn(email: string, password: string): Promise<AuthSession> {
  const result = await cognitoRequest<{
    AuthenticationResult?: {
      IdToken: string;
      AccessToken: string;
      RefreshToken?: string;
    };
  }>("InitiateAuth", {
    AuthFlow: "USER_PASSWORD_AUTH",
    ClientId: APP_CONFIG.cognitoClientId,
    AuthParameters: {
      USERNAME: email,
      PASSWORD: password,
    },
  });

  if (!result.AuthenticationResult?.IdToken) {
    throw new Error("Login did not return a valid session token");
  }

  const session: AuthSession = {
    email,
    idToken: result.AuthenticationResult.IdToken,
    accessToken: result.AuthenticationResult.AccessToken,
    refreshToken: result.AuthenticationResult.RefreshToken,
  };
  localStorage.setItem(TOKEN_STORAGE_KEY, JSON.stringify(session));
  return session;
}

export function loadSession(): AuthSession | null {
  try {
    const raw = localStorage.getItem(TOKEN_STORAGE_KEY);
    return raw ? (JSON.parse(raw) as AuthSession) : null;
  } catch {
    return null;
  }
}

export function signOut(): void {
  localStorage.removeItem(TOKEN_STORAGE_KEY);
}
