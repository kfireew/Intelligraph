import { requestJson } from "./apiClient";
import { endpoints } from "../config/endpoints";

export const projectsService = {
  list: () => requestJson(endpoints.projects),
  getStatus: (pid) => requestJson(endpoints.projectStatus(pid)),
  clone: ({ gitUrl, name, branch, type = "bitbucket", accessToken, authMode }) =>
    requestJson(endpoints.projectClone, {
      method: "POST",
      body: JSON.stringify({
        git_url: gitUrl,
        name,
        ...(branch ? { branch } : {}),
        type,
        ...(accessToken ? {
          access_token: accessToken,
          auth_mode: authMode || "bitbucket_datacenter_bearer",
        } : {}),
      }),
    }),
  rename: (pid, name) =>
    requestJson(endpoints.projectDetail(pid), {
      method: "PATCH",
      body: JSON.stringify({ name }),
    }),
  delete: (pid) =>
    requestJson(endpoints.projectDetail(pid), { method: "DELETE" }),
  pull: (pid, branch) =>
    requestJson(endpoints.projectPull(pid), {
      method: "POST",
      body: JSON.stringify(branch ? { branch } : {}),
    }),
  branches: (pid) =>
    requestJson(endpoints.projectBranches(pid)),
  updateToken: (pid, token) =>
    requestJson(endpoints.projectToken(pid), {
      method: "POST",
      body: JSON.stringify({ token }),
    }),
  share: (pid) =>
    requestJson(endpoints.projectShare(pid), { method: "POST" }),
  join: (shareKey, bitbucketToken) =>
    requestJson(endpoints.shareJoin, {
      method: "POST",
      body: JSON.stringify({ share_key: shareKey, bitbucket_token: bitbucketToken }),
    }),
  getGraphData: (pid) => requestJson(endpoints.projectGraphData(pid)),
};