from illumio_ops.domain.policy_resolver import ip_list_networks


def test_ip_list_networks_take_exclusions_out_and_drop_fqdns():
    ipl = {"href": "/x", "ip_ranges": [{"from_ip": "10.0.0.0/24"},
                                      {"from_ip": "10.0.0.128/25", "exclusion": True},
                                      {"from_ip": "192.168.1.10", "to_ip": "192.168.1.11"}],
           "fqdns": [{"fqdn": "example.com"}]}
    assert ip_list_networks(ipl) == ("10.0.0.0/25", "192.168.1.10/31")
