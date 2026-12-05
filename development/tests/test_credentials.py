from kb.credentials import (
    local_credential_answer,
    username_evidence,
    username_lookup_query,
)


def test_local_credential_answer_requires_host_match():
    evidence = [{"text": (
        "测试服务器\n地址：10.0.0.1\n用途：验证\npassword: mock-secret!\nssh root@10.0.0.1"
        "\n\n开发服务器\npassword: other-secret!\nssh root@10.0.0.2"
    )}]
    uncertain = local_credential_answer("池盘的 ssh root 密码是什么", evidence)
    assert "不能据此给出" in uncertain
    assert "mock-secret" not in uncertain
    assert "[1]" in uncertain

    matched = local_credential_answer("测试服务器的ssh的root密码是什么", evidence)
    assert "mock\\-secret\\!" in matched
    assert "other-secret" not in matched
    assert "[1]" in matched


def test_username_lookup_distinguishes_production_environments():
    evidence = [
        {"text": (
            "生产：\nusername: prod-panel\npassword: mock-secret"
            "\n\n测试：\nusername: test-panel"
            "\n\n北京项目 -- 生产\nusername: prod-project"
        )},
        {"text": "Java username 字段说明"},
    ]
    query = "生产环境的username是啥？"
    assert username_lookup_query(query)
    assert username_evidence(query, evidence) == evidence[:1]
    answer = local_credential_answer(query, evidence[:1])
    assert r"prod\-panel" in answer
    assert r"prod\-project" in answer
    assert "test-panel" not in answer
    assert "mock-secret" not in answer
    assert "北京项目 -- 生产" in answer


def test_filename_context_is_removed_before_matching_environment():
    evidence = [{"text": (
        "生产：\nusername: prod-panel"
        "\n\n北京奥瑞欣 -- 生产\nusername: project-panel"
        "\n\ndemo 环境\nusername: demo-panel"
    )}]
    generic = "readme.txt 中生产环境的 username 是什么？"
    assert username_evidence(generic, evidence) == evidence
    assert "prod\\-panel" in local_credential_answer(generic, evidence)
    specific = "readme.txt 中北京奥瑞欣生产环境的 username 是什么？"
    answer = local_credential_answer(specific, evidence)
    assert "project\\-panel" in answer
    assert "prod-panel" not in answer
    demo = local_credential_answer("readme.txt 中 demo 环境的 username 是什么？", evidence)
    assert "demo\\-panel" in demo


def test_combined_username_and_ssh_password_stay_in_one_host_record():
    evidence = [{"text": (
        "北京奥瑞欣 -- 生产\nusername: project-panel\npassword: panel-secret"
        "\nssh密码: ssh-secret 端口：37212"
        "\n\n其他项目 -- 测试\nusername: test-panel\nssh密码: test-ssh"
    )}]
    question = "帮我看下在readme文档中的，我所配置的北京奥瑞欣的username是啥？ssh的密码是啥？"
    answer = local_credential_answer(question, evidence)
    assert "username" in answer and "SSH 密码" in answer
    assert "project\\-panel" in answer
    assert "ssh\\-secret" in answer
    assert "panel-secret" not in answer
    assert "test-ssh" not in answer
    ssh_only = local_credential_answer("readme.txt 中北京奥瑞欣的 SSH 密码是什么？", evidence)
    assert "ssh\\-secret" in ssh_only
    assert "panel-secret" not in ssh_only
    assert "test-ssh" not in ssh_only

