import { FunctionComponent, useMemo } from "react";
import { Anchor } from "@mantine/core";
import {
  CollapseBox,
  Layout,
  Message,
  MultiSelector,
  Number,
  Password,
  ProviderTestButton,
  Section,
  Selector,
  Text,
} from "@/pages/Settings/components";
import { useSettingValue } from "@/pages/Settings/utilities/hooks";
import { ProviderList } from "./list";
import { antiCaptchaOption } from "./options";

// Must render inside Layout, since the settings hooks need the form context it provides.
const FlareSolverrProviderSelector: FunctionComponent = () => {
  const enabledProviders = useSettingValue<string[]>(
    "settings-general-enabled_providers",
  );
  const options = useMemo(
    () =>
      (enabledProviders ?? []).map((key) => ({
        value: key,
        label:
          ProviderList.find((provider) => provider.key === key)?.name ?? key,
      })),
    [enabledProviders],
  );

  return (
    <MultiSelector
      clearable
      searchable
      label="Providers that use FlareSolverr"
      placeholder="Select providers..."
      options={options}
      settingKey="settings-flaresolverr-protected_providers"
    ></MultiSelector>
  );
};

const SettingsProvidersProtectionView: FunctionComponent = () => {
  return (
    <Layout name="Providers">
      <Section header="Anti-Captcha Options">
        <Selector
          clearable
          label={"Choose the anti-captcha provider you want to use"}
          placeholder="Select a provider"
          settingKey="settings-general-anti_captcha_provider"
          options={antiCaptchaOption}
        ></Selector>
        <Message></Message>
        <CollapseBox
          settingKey="settings-general-anti_captcha_provider"
          on={(value) => value === "anti-captcha"}
        >
          <Text
            label="Account Key"
            settingKey="settings-anticaptcha-anti_captcha_key"
          ></Text>
          <Anchor href="http://getcaptchasolution.com/eixxo1rsnw">
            Anti-Captcha.com
          </Anchor>
          <Message>Link to subscribe</Message>
        </CollapseBox>
        <CollapseBox
          settingKey="settings-general-anti_captcha_provider"
          on={(value) => value === "death-by-captcha"}
        >
          <Text
            label="Username"
            settingKey="settings-deathbycaptcha-username"
          ></Text>
          <Password
            label="Password"
            settingKey="settings-deathbycaptcha-password"
          ></Password>
          <Anchor href="https://www.deathbycaptcha.com">
            DeathByCaptcha.com
          </Anchor>
          <Message>Link to subscribe</Message>
        </CollapseBox>
        <CollapseBox
          settingKey="settings-general-anti_captcha_provider"
          on={(value) => value === "captchaai"}
        >
          <Text
            label="Account Key"
            settingKey="settings-captchaai-captchaai_key"
          ></Text>
          <Anchor href="https://captchaai.com">CaptchaAI.com</Anchor>
          <Message>Link to subscribe</Message>
        </CollapseBox>
      </Section>
      <Section header="FlareSolverr">
        <Text
          label="URL"
          placeholder="http://flaresolverr:8191"
          settingKey="settings-flaresolverr-url"
        ></Text>
        <Number
          label="Maximum open browser sessions"
          min={1}
          settingKey="settings-flaresolverr-max_sessions"
        ></Number>
        <Number
          label="Timeout (seconds)"
          min={1}
          settingKey="settings-flaresolverr-timeout"
        ></Number>
        <FlareSolverrProviderSelector></FlareSolverrProviderSelector>
        <Message>
          Only the selected enabled providers send their requests through
          FlareSolverr.
        </Message>
        <ProviderTestButton
          category="flaresolverr"
          settingKey="settings-flaresolverr-url"
          checkRoot
        ></ProviderTestButton>
      </Section>
    </Layout>
  );
};

export default SettingsProvidersProtectionView;
