export const APP_CONFIG = {
  apiEndpoint: (import.meta.env.VITE_API_ENDPOINT || "").replace(/\/+$/, ""),
  awsRegion: import.meta.env.VITE_AWS_REGION || "ap-southeast-2",
  cognitoClientId: import.meta.env.VITE_COGNITO_CLIENT_ID || "",
};
